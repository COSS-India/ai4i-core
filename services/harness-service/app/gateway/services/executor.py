"""Tool-call pipeline (design.md §6.4 steps 2–7), and the single test call a
tool or agent review makes."""

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Optional

import httpx
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from jsonschema.exceptions import best_match
from referencing.exceptions import Unresolvable

from app.core import errors as ec
from app.core.json_schema import schema_errors
from app.gateway.schemas import Binding, CallTarget, ToolCallRequest, ToolCallResponse
from app.gateway.services.auth_client import RunIdentity
from app.gateway.services.credentials import credential_headers
from app.gateway.services.egress import EgressDenied, EgressSessionFactory, RequestTooLarge
from app.gateway.services.mcp_client import McpError, McpSession
from app.gateway.services.openapi_adapter import OpenApiBindingError, call_operation
from app.gateway.services.output import truncate_utf8
from app.gateway.services.output_check import output_errors
from app.gateway.services.python_tools.client import PythonRunnerClient, PythonRunnerUnavailable
from app.gateway.services.python_tools.wire import Credential as RunnerCredential
from app.gateway.services.registry_client import BindingNotShared, BindingResolver

logger = logging.getLogger(__name__)

_CALLABLE_VERSION_STATUSES = {"published", "deprecated"}


@dataclass
class ExecutionResult:
    response: ToolCallResponse
    tool_id: Optional[str] = None


@dataclass
class CallOutcome:
    response: ToolCallResponse
    # Where an ok output breaks the output schema (the response is then an
    # OUTPUT_SCHEMA_MISMATCH error), and that output, cut to max_output_bytes.
    output_errors: list[str] = field(default_factory=list)
    output: Optional[str] = None


def _error(code: str, message: str) -> ToolCallResponse:
    return ToolCallResponse(status="error", content=message, truncated=False, error_code=code)


def _status_error(binding: Binding) -> Optional[ToolCallResponse]:
    if binding.server.status != "active":
        return _error(ec.TOOL_SUSPENDED, "The tool server is suspended.")
    if binding.tool_removed:
        return _error(ec.TOOL_NOT_PUBLISHED, "The tool is no longer on its server.")
    if binding.tool_status != "published":
        return _error(ec.TOOL_NOT_PUBLISHED, "The tool is not published.")
    if binding.agent_status != "active":
        return _error(ec.AGENT_SUSPENDED, "The agent is suspended.")
    if binding.agent_version_status not in _CALLABLE_VERSION_STATUSES:
        return _error(ec.AGENT_VERSION_NOT_PUBLISHED, "The agent version is not published.")
    return None


def _validation_error(schema: dict, arguments: dict) -> Optional[str]:
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        return "The tool's input schema is invalid."
    try:
        error = best_match(schema_errors(schema, arguments))
    except Unresolvable:
        return "The tool's input schema has an unresolvable $ref."
    if error is None:
        return None
    location = "/".join(str(p) for p in error.absolute_path)
    return f"{location}: {error.message}" if location else error.message


class ToolExecutor:
    def __init__(
        self,
        resolver: BindingResolver,
        egress_factory: EgressSessionFactory,
        max_response_bytes: int,
        python_runner: Optional[PythonRunnerClient] = None,
    ):
        self._resolver = resolver
        self._egress_factory = egress_factory
        self._max_response_bytes = max_response_bytes
        # None (PYTHON_RUNNER_URL unset): custom_python tools are not called.
        self._python = python_runner

    async def execute(self, identity: RunIdentity, request: ToolCallRequest) -> ExecutionResult:
        # RegistryUnavailable propagates: the route answers 503 so the runtime can tell
        # an outage (nothing was called) from a failing tool.
        try:
            binding = await self._resolver.resolve(identity.tenant_id, identity.agent_version_id, request.exposed_name)
        except BindingNotShared:
            return ExecutionResult(
                _error(
                    ec.TOOL_NOT_SHARED,
                    f"Tool '{request.exposed_name}' is no longer shared with your institution by its owner.",
                )
            )
        if binding is None:
            return ExecutionResult(
                _error(ec.TOOL_NOT_BOUND, f"Tool '{request.exposed_name}' is not bound to this agent.")
            )
        blocked = _status_error(binding)
        if blocked is not None:
            return ExecutionResult(blocked, binding.tool_id)
        return ExecutionResult((await self.call(binding, request.arguments)).response, binding.tool_id)

    async def call(self, target: CallTarget, arguments: dict) -> CallOutcome:
        """One call of ``target`` with ``arguments``: input checked against the
        input schema, output against the output schema. Statuses are the
        caller's to check."""
        if target.server.auth_header and target.credential is None:
            return CallOutcome(
                _error(
                    ec.TOOL_CREDENTIAL_MISSING,
                    "The tool server needs an API key, and your institution has not set one.",
                )
            )
        message = _validation_error(target.input_schema, arguments)
        if message is not None:
            return CallOutcome(_error(ec.INVALID_ARGUMENTS, message))
        try:
            return await self._call_upstream(target, arguments)
        except Exception:
            logger.exception("Unexpected tool-call failure")
            return CallOutcome(_error(ec.INTERNAL_ERROR, "The tool call failed."))

    async def _call_python(self, target: CallTarget, arguments: dict) -> CallOutcome:
        """A custom_python tool: the method runs in the Python tool runner
        (python_tools/client.py), never in this process."""
        if not target.server.python_code:
            return CallOutcome(_error(ec.TOOL_MISCONFIGURED, "The tool server has no Python code."))
        if self._python is None:
            return CallOutcome(_error(ec.TOOL_MISCONFIGURED, "Custom Python tools are not enabled here."))
        # The key, if any, goes only to requests to the server's endpoint_url origin.
        key = None
        if target.credential and target.server.endpoint_url:
            key = RunnerCredential(endpoint_url=target.server.endpoint_url, headers=credential_headers(target.credential))
        try:
            run = await self._python.call(
                target.server.python_code, target.upstream_name, arguments, target.timeout_ms / 1000, credential=key
            )
        except PythonRunnerUnavailable as exc:
            return CallOutcome(_error(ec.TOOL_RUNNER_UNAVAILABLE, str(exc)))
        if run.timed_out:
            return CallOutcome(
                _error(ec.UPSTREAM_TIMEOUT, f"The tool did not respond within {target.timeout_ms} ms.")
            )
        if not run.ok:
            content, _ = truncate_utf8(run.output, target.max_output_bytes)
            return CallOutcome(_error(ec.UPSTREAM_ERROR, content))
        return self._outcome(target, "ok", None, run.output, capped=False)

    async def _call_upstream(self, target: CallTarget, arguments: dict) -> CallOutcome:
        if target.server.source_type == "custom_python":
            return await self._call_python(target, arguments)
        timeout_s = target.timeout_ms / 1000
        creds = credential_headers(target.credential)
        capped = False
        try:
            async with asyncio.timeout(timeout_s), self._egress_factory(timeout_s) as egress:
                if target.server.source_type == "mcp_remote":
                    session = McpSession(
                        egress,
                        target.server.endpoint_url,
                        creds,
                        self._max_response_bytes,
                        target.server.protocol_version,
                    )
                    await session.initialize()
                    text, is_error = await session.call_tool(target.upstream_name, arguments)
                    status, error_code = ("error", ec.UPSTREAM_ERROR) if is_error else ("ok", None)
                else:
                    if not target.http_binding:
                        return CallOutcome(_error(ec.TOOL_MISCONFIGURED, "The tool has no HTTP binding."))
                    code, text, capped = await call_operation(
                        egress, target.http_binding, arguments, creds, self._max_response_bytes
                    )
                    if 200 <= code < 300:
                        status, error_code = "ok", None
                    else:
                        status, error_code = "error", ec.UPSTREAM_ERROR
                        text = f"HTTP {code}: {text}"
        except (TimeoutError, httpx.TimeoutException):
            return CallOutcome(
                _error(ec.UPSTREAM_TIMEOUT, f"The tool did not respond within {target.timeout_ms} ms.")
            )
        except EgressDenied as exc:
            return CallOutcome(_error(ec.EGRESS_DENIED, f"Egress denied: {exc}"))
        except (RequestTooLarge, OpenApiBindingError) as exc:
            return CallOutcome(_error(ec.INVALID_ARGUMENTS, str(exc)))
        except McpError as exc:
            # The text can come from the upstream: it is cut like any output.
            return CallOutcome(_error(ec.UPSTREAM_ERROR, truncate_utf8(str(exc), target.max_output_bytes)[0]))
        except httpx.ConnectError:
            return CallOutcome(_error(ec.UPSTREAM_UNREACHABLE, "The tool's server could not be reached."))
        except httpx.HTTPError as exc:
            return CallOutcome(_error(ec.UPSTREAM_ERROR, f"The upstream request failed ({type(exc).__name__})."))
        return self._outcome(target, status, error_code, text, capped)

    @staticmethod
    def _outcome(
        target: CallTarget, status: str, error_code: Optional[str], text: str, capped: bool
    ) -> CallOutcome:
        """The response for an upstream answer: an ok output is checked against
        the output schema, and cut to the tool's max_output_bytes."""
        problems: list[str] = []
        if status == "ok" and not capped:
            problems = output_errors(target.output_schema, text)
        elif status == "ok" and target.output_schema is not None:
            problems = ["The output exceeds the response size limit, so it can't be checked."]
        content, truncated = truncate_utf8(text, target.max_output_bytes)
        if problems:
            return CallOutcome(
                _error(
                    ec.OUTPUT_SCHEMA_MISMATCH,
                    "The tool's output does not match its output schema: " + "; ".join(problems),
                ),
                problems,
                content,
            )
        return CallOutcome(
            ToolCallResponse(status=status, content=content, truncated=truncated or capped, error_code=error_code)
        )
