"""Clients for the registry (in-process), auth-service and the LLM, plus the
in-process tool gateway (app/gateway/).

Every outgoing HTTP call carries the current W3C trace context (``traceparent``).
"""

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

import httpx
from ai4i_core.exceptions import AppError, EntityNotFoundError
from opentelemetry import propagate, trace
from opentelemetry.context import Context
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings
from app.core import errors
from app.core.errors import RunTerminated, TransientError
from app.gateway.routes.tool_calls import ToolCallRejected, run_tool_call
from app.gateway.schemas import ToolCallRequest
from app.gateway.services.registry_client import RegistryUnavailable
from app.gateway.state import GatewayState
from app.registry.database import session_factory
from app.registry.services import resolve as registry_resolve

logger = logging.getLogger(__name__)


def _trace_headers(context: Optional[Context] = None) -> dict[str, str]:
    """W3C `traceparent`, plus `X-Correlation-ID` = the run's trace id: inference-service
    and tool-gateway key their exported spans and usage records on the correlation id,
    so this puts every span of a run under one trace id."""
    carrier: dict[str, str] = {}
    propagate.inject(carrier, context=context)
    correlation_id = _correlation_id(context)
    if correlation_id:
        carrier["X-Correlation-ID"] = correlation_id
    return carrier


def _correlation_id(context: Optional[Context] = None) -> Optional[str]:
    span_context = trace.get_current_span(context).get_span_context()
    return f"{span_context.trace_id:032x}" if span_context.is_valid else None


def _error_code_from_json(body: dict) -> Optional[str]:
    """Pull a machine code out of the error envelopes used across the platform."""
    if not isinstance(body, dict):
        return None
    for candidate in (
        body.get("error_code"),
        body.get("error") if isinstance(body.get("error"), str) else None,
        (body.get("error") or {}).get("code") if isinstance(body.get("error"), dict) else None,
        (body.get("detail") or {}).get("code") if isinstance(body.get("detail"), dict) else None,
    ):
        if isinstance(candidate, str) and candidate:
            return candidate
    return None


def _error_code(response: httpx.Response) -> Optional[str]:
    try:
        return _error_code_from_json(response.json())
    except ValueError:
        return None


@dataclass
class HTTPFailure(Exception):
    status_code: int
    code: Optional[str]

    def __str__(self) -> str:
        return f"HTTP {self.status_code} {self.code or ''}".strip()


@dataclass
class ResolvedTool:
    exposed_name: str
    description: str
    input_schema: dict
    side_effect: str


@dataclass
class ResolvedSkill:
    name: str
    description: str
    content: str


@dataclass
class ResolvedAgent:
    agent_id: str
    tenant_id: int
    name: str
    status: str
    agent_version_id: str
    version: int
    spec: dict
    model_service_id: str
    supports_parallel_tool_calls: bool
    tools: list[ResolvedTool]
    skills: list[ResolvedSkill] = field(default_factory=list)
    # Bound tools the run can't call now, with the reason; a run doesn't start while any exist.
    unavailable_tools: list[str] = field(default_factory=list)

    @classmethod
    def from_json(cls, body: dict) -> "ResolvedAgent":
        return cls(
            agent_id=str(body["agent_id"]),
            tenant_id=int(body["tenant_id"]),
            name=body["name"],
            status=body["status"],
            agent_version_id=str(body["agent_version_id"]),
            version=int(body["version"]),
            spec=body.get("spec") or {},
            model_service_id=body["model_service_id"],
            supports_parallel_tool_calls=bool(body.get("supports_parallel_tool_calls")),
            tools=[
                ResolvedTool(
                    exposed_name=t["exposed_name"],
                    description=t.get("description") or "",
                    input_schema=t.get("input_schema") or {"type": "object", "properties": {}},
                    side_effect=t.get("side_effect") or "write",
                )
                for t in body.get("tools") or []
            ],
            skills=[
                ResolvedSkill(name=s["name"], description=s.get("description") or "", content=s.get("content") or "")
                for s in body.get("skills") or []
            ],
            unavailable_tools=list(body.get("unavailable_tools") or []),
        )


@dataclass
class LLMResult:
    message: dict
    finish_reason: Optional[str]
    input_tokens: int
    output_tokens: int
    latency_ms: int


@dataclass
class ToolResult:
    status: str
    content: str
    truncated: bool
    error_code: Optional[str]
    latency_ms: int


class Clients:
    def __init__(self, http: httpx.AsyncClient, settings: Settings, gateway: GatewayState):
        self.http = http
        self.settings = settings
        self.gateway = gateway

    def _internal_headers(self) -> dict[str, str]:
        return {"X-Internal-Service-Token": self.settings.internal_service_token}

    # ── agent registry (same process) ─────────────────────────────────────
    async def resolve_agent(self, agent_id: str, tenant_id: int, version: Optional[int]) -> Optional[ResolvedAgent]:
        """The runnable agent version; None when the agent or a published version isn't there."""
        try:
            agent_uuid = uuid.UUID(agent_id)
        except ValueError:
            return None
        try:
            async with session_factory()() as session:
                resolved = await registry_resolve.resolve_agent(session, agent_uuid, tenant_id, version)
        except EntityNotFoundError:
            return None
        except AppError as exc:
            raise HTTPFailure(exc.status_code, exc.code) from exc
        except (SQLAlchemyError, OSError) as exc:
            raise TransientError(f"registry unavailable: {type(exc).__name__}") from exc
        return ResolvedAgent.from_json(resolved.model_dump(mode="json"))

    # ── auth-service ──────────────────────────────────────────────────────
    async def mint_run_token(self, body: dict) -> str:
        try:
            response = await self.http.post(
                f"{self.settings.auth_service_url}/internal/run-tokens",
                json=body,
                headers={**self._internal_headers(), **_trace_headers()},
                timeout=self.settings.internal_http_timeout_s,
            )
        except httpx.HTTPError as exc:
            raise TransientError(f"auth-service unreachable: {type(exc).__name__}") from exc
        if response.status_code >= 500:
            raise TransientError(f"auth-service run-token mint returned {response.status_code}")
        if response.status_code != 200:
            raise HTTPFailure(response.status_code, _error_code(response))
        return response.json()["token"]

    async def revoke_run(self, run_id: str) -> None:
        response = await self.http.post(
            f"{self.settings.auth_service_url}/internal/runs/{run_id}/revoke",
            headers={**self._internal_headers(), **_trace_headers()},
            timeout=self.settings.internal_http_timeout_s,
        )
        response.raise_for_status()

    # ── inference-service ─────────────────────────────────────────────────
    async def chat(self, token: str, payload: dict, context: Context) -> LLMResult:
        started = time.monotonic()
        try:
            response = await self.http.post(
                f"{self.settings.llm_base_url}/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {token}", **_trace_headers(context)},
            )
        except httpx.HTTPError as exc:
            raise HTTPFailure(0, type(exc).__name__) from exc
        latency_ms = int((time.monotonic() - started) * 1000)
        if response.status_code != 200:
            raise HTTPFailure(response.status_code, _error_code(response))
        body = response.json()
        choice = (body.get("choices") or [{}])[0]
        usage = body.get("usage") or {}
        return LLMResult(
            message=choice.get("message") or {},
            finish_reason=choice.get("finish_reason"),
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            latency_ms=latency_ms,
        )

    # ── tool gateway (in-process, app/gateway/) ─────────────────────────────
    async def call_tool(self, token: str, body: dict, context: Context) -> ToolResult:
        """RegistryUnavailable (registry database unreachable) or an unavailable
        auth-service means the call never reached the tool, so both are
        retried with backoff; once retries are exhausted the run fails. Any
        other failure is returned to the model as a tool error."""
        started = time.monotonic()
        request = ToolCallRequest.model_validate(body)
        attempts = self.settings.tool_call_retry_attempts
        for attempt in range(attempts):
            try:
                response = await run_tool_call(
                    token, request, self.gateway, trace_context=context, correlation_id=_correlation_id(context)
                )
                break
            except ToolCallRejected as exc:
                if exc.status_code in (401, 403, 429):
                    raise HTTPFailure(exc.status_code, _error_code_from_bytes(exc.body)) from exc
                # 503: auth-service unavailable — same retry bucket as RegistryUnavailable.
            except RegistryUnavailable:
                pass
            except Exception:
                logger.exception("tool call failed unexpectedly", extra={"context": {"exposed_name": request.exposed_name}})
                return ToolResult(
                    status="error",
                    content="The tool call failed.",
                    truncated=False,
                    error_code=errors.INTERNAL_ERROR,
                    latency_ms=int((time.monotonic() - started) * 1000),
                )
            if attempt + 1 < attempts:
                await asyncio.sleep(self.settings.tool_call_retry_backoff_s * 2**attempt)
        else:
            raise RunTerminated(
                "failed",
                errors.TOOL_GATEWAY_UNAVAILABLE,
                f"Tool gateway unavailable after {attempts} attempts.",
            )
        latency_ms = int((time.monotonic() - started) * 1000)
        return ToolResult(
            status=response.status,
            content=response.content,
            truncated=response.truncated,
            error_code=response.error_code,
            latency_ms=response.latency_ms or latency_ms,
        )


def _error_code_from_bytes(body: bytes) -> Optional[str]:
    try:
        return _error_code_from_json(json.loads(body))
    except ValueError:
        return None
