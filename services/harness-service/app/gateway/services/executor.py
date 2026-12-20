"""Tool-call pipeline (design.md §6.4 steps 2–7)."""

import asyncio
import logging
from dataclasses import dataclass
from typing import Callable, Optional

import httpx
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from jsonschema.exceptions import best_match
from referencing import Registry
from referencing.exceptions import Unresolvable

from app.gateway.core import error_codes as ec
from app.gateway.schemas import Binding, ToolCallRequest, ToolCallResponse
from app.gateway.services.auth_client import RunIdentity
from app.gateway.services.credentials import credential_headers
from app.gateway.services.egress import EgressDenied, EgressSession, RequestTooLarge
from app.gateway.services.mcp_client import McpError, McpSession
from app.gateway.services.openapi_adapter import OpenApiBindingError, call_operation
from app.gateway.services.output import truncate_utf8
from app.gateway.services.registry_client import BindingNotShared, BindingResolver

logger = logging.getLogger(__name__)

_CALLABLE_VERSION_STATUSES = {"published", "deprecated"}

EgressSessionFactory = Callable[[float], EgressSession]


@dataclass
class ExecutionResult:
    response: ToolCallResponse
    tool_version_id: Optional[str] = None
    tool_id: Optional[str] = None


def _error(code: str, message: str) -> ToolCallResponse:
    return ToolCallResponse(status="error", content=message, truncated=False, error_code=code)


def _status_error(binding: Binding) -> Optional[ToolCallResponse]:
    if binding.server.status != "active":
        return _error(ec.TOOL_SUSPENDED, "The tool server is suspended.")
    if binding.tool_status != "active":
        return _error(ec.TOOL_BLOCKED, "The tool is blocked.")
    if binding.tool_version_status not in _CALLABLE_VERSION_STATUSES:
        return _error(ec.TOOL_BLOCKED, "The tool version is not published.")
    if binding.agent_status != "active":
        return _error(ec.AGENT_SUSPENDED, "The agent is suspended.")
    if binding.agent_version_status not in _CALLABLE_VERSION_STATUSES:
        return _error(ec.AGENT_VERSION_NOT_PUBLISHED, "The agent version is not published.")
    if binding.side_effect == "write" and binding.approval_mode != "never":
        return _error(ec.TOOL_BLOCKED, "Write tools need approval_mode=never on the binding.")
    return None


def _validation_error(schema: dict, arguments: dict) -> Optional[str]:
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        return "The tool's input schema is invalid."
    # Empty registry: jsonschema would otherwise fetch remote $refs itself, bypassing egress policy.
    try:
        error = best_match(Draft202012Validator(schema, registry=Registry()).iter_errors(arguments))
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
    ):
        self._resolver = resolver
        self._egress_factory = egress_factory
        self._max_response_bytes = max_response_bytes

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
        result = ExecutionResult(_error(ec.UPSTREAM_ERROR, ""), binding.tool_version_id, binding.tool_id)

        blocked = _status_error(binding)
        if blocked is not None:
            result.response = blocked
            return result

        arguments = {**request.arguments, **(binding.arg_constraints or {})}
        message = _validation_error(binding.input_schema, arguments)
        if message is not None:
            result.response = _error(ec.INVALID_ARGUMENTS, message)
            return result

        try:
            result.response = await self._call_upstream(binding, arguments)
        except Exception:
            logger.exception("Unexpected tool-call failure")
            result.response = _error(ec.UPSTREAM_ERROR, "The tool call failed.")
        return result

    async def _call_upstream(self, binding: Binding, arguments: dict) -> ToolCallResponse:
        timeout_s = binding.timeout_ms / 1000
        creds = credential_headers(binding.credential)
        capped = False
        try:
            async with asyncio.timeout(timeout_s), self._egress_factory(timeout_s) as egress:
                if binding.server.source_type == "mcp_remote":
                    session = McpSession(
                        egress,
                        binding.server.endpoint_url,
                        creds,
                        self._max_response_bytes,
                        binding.server.protocol_version,
                    )
                    await session.initialize()
                    text, is_error = await session.call_tool(binding.upstream_name, arguments)
                    status, error_code = ("error", ec.UPSTREAM_ERROR) if is_error else ("ok", None)
                else:
                    if not binding.http_binding:
                        return _error(ec.TOOL_MISCONFIGURED, "The tool has no HTTP binding.")
                    code, text, capped = await call_operation(
                        egress, binding.http_binding, arguments, creds, self._max_response_bytes
                    )
                    if 200 <= code < 300:
                        status, error_code = "ok", None
                    else:
                        status, error_code = "error", ec.UPSTREAM_ERROR
                        text = f"HTTP {code}: {text}"
        except (TimeoutError, httpx.TimeoutException):
            return _error(ec.UPSTREAM_TIMEOUT, f"The tool did not respond within {binding.timeout_ms} ms.")
        except EgressDenied as exc:
            return _error(ec.EGRESS_DENIED, f"Egress denied: {exc}")
        except (RequestTooLarge, OpenApiBindingError) as exc:
            return _error(ec.INVALID_ARGUMENTS, str(exc))
        except McpError as exc:
            return _error(ec.UPSTREAM_ERROR, str(exc))
        except httpx.HTTPError as exc:
            return _error(ec.UPSTREAM_ERROR, f"The upstream request failed ({type(exc).__name__}).")

        content, truncated = truncate_utf8(text, binding.max_output_bytes)
        return ToolCallResponse(
            status=status, content=content, truncated=truncated or capped, error_code=error_code
        )
