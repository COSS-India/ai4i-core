"""HTTP clients for platform-core, auth-service, inference-service and tool-gateway.

Every outgoing call carries the current W3C trace context (``traceparent``).
"""

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Optional

import httpx
from opentelemetry import propagate, trace
from opentelemetry.context import Context

from app.core.config import Settings
from app.core import errors
from app.core.errors import RunTerminated, TransientError

logger = logging.getLogger(__name__)


def _trace_headers(context: Optional[Context] = None) -> dict[str, str]:
    """W3C `traceparent`, plus `X-Correlation-ID` = the run's trace id: inference-service
    and tool-gateway key their exported spans and usage records on the correlation id,
    so this puts every span of a run under one trace id."""
    carrier: dict[str, str] = {}
    propagate.inject(carrier, context=context)
    span_context = trace.get_current_span(context).get_span_context()
    if span_context.is_valid:
        carrier["X-Correlation-ID"] = f"{span_context.trace_id:032x}"
    return carrier


def _error_code(response: httpx.Response) -> Optional[str]:
    """Pull a machine code out of the error envelopes used across the platform."""
    try:
        body = response.json()
    except ValueError:
        return None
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
    def __init__(self, http: httpx.AsyncClient, settings: Settings):
        self.http = http
        self.settings = settings

    def _internal_headers(self) -> dict[str, str]:
        return {"X-Internal-Service-Token": self.settings.internal_service_token}

    # ── platform-core ─────────────────────────────────────────────────────
    async def resolve_agent(self, agent_id: str, tenant_id: int, version: Optional[int]) -> Optional[ResolvedAgent]:
        """GET /internal/agents/{id}/resolved. None on 404."""
        params: dict[str, Any] = {"tenant_id": tenant_id}
        if version is not None:
            params["version"] = version
        try:
            response = await self.http.get(
                f"{self.settings.platform_core_url}/internal/agents/{agent_id}/resolved",
                params=params,
                headers={**self._internal_headers(), **_trace_headers()},
            )
        except httpx.HTTPError as exc:
            raise TransientError(f"platform-core unreachable: {type(exc).__name__}") from exc
        if response.status_code == 404:
            return None
        if response.status_code >= 500:
            raise TransientError(f"platform-core resolve returned {response.status_code}")
        if response.status_code != 200:
            raise HTTPFailure(response.status_code, _error_code(response))
        return ResolvedAgent.from_json(response.json())

    # ── auth-service ──────────────────────────────────────────────────────
    async def mint_run_token(self, body: dict) -> str:
        try:
            response = await self.http.post(
                f"{self.settings.auth_service_url}/internal/run-tokens",
                json=body,
                headers={**self._internal_headers(), **_trace_headers()},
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

    # ── tool-gateway ──────────────────────────────────────────────────────
    async def call_tool(self, token: str, body: dict, context: Context, *, read_only: bool = False) -> ToolResult:
        """A connect failure or a gateway 503 means the call never reached the tool
        (the gateway answers 503 before any upstream request), so both are retried
        with backoff; once retries are exhausted the run fails. A connection the
        gateway dropped before answering (e.g. a pooled keep-alive connection to a
        restarted pod) may or may not have run the call, so it is retried only for
        read tools. Any other failure is returned to the model as a tool error."""
        started = time.monotonic()
        attempts = self.settings.tool_gateway_attempts
        for attempt in range(attempts):
            try:
                response = await self.http.post(
                    f"{self.settings.tool_gateway_url}/internal/v1/tool-calls",
                    json=body,
                    headers={"Authorization": f"Bearer {token}", **_trace_headers(context)},
                )
            except httpx.ConnectError:
                response = None
            except httpx.RemoteProtocolError as exc:
                if not read_only:
                    return ToolResult(
                        status="error",
                        content=f"Tool gateway dropped the connection ({type(exc).__name__}); "
                                "the write tool was not retried and its effect is unknown.",
                        truncated=False,
                        error_code="TOOL_RESULT_UNKNOWN",
                        latency_ms=int((time.monotonic() - started) * 1000),
                    )
                response = None
            except httpx.HTTPError as exc:
                return ToolResult(
                    status="error",
                    content=f"Tool gateway request failed ({type(exc).__name__}).",
                    truncated=False,
                    error_code="UPSTREAM_ERROR",
                    latency_ms=int((time.monotonic() - started) * 1000),
                )
            if response is not None and response.status_code != 503:
                break
            if attempt + 1 < attempts:
                await asyncio.sleep(self.settings.tool_gateway_backoff_s * 2**attempt)
        else:
            raise RunTerminated(
                "failed",
                errors.TOOL_GATEWAY_UNAVAILABLE,
                f"Tool gateway unavailable after {attempts} attempts.",
            )
        latency_ms = int((time.monotonic() - started) * 1000)
        # 429: the run's budget or quota is exhausted (validate's code passes through).
        if response.status_code in (401, 403, 429):
            raise HTTPFailure(response.status_code, _error_code(response))
        if response.status_code != 200:
            return ToolResult(
                status="error",
                content=f"Tool gateway returned HTTP {response.status_code}.",
                truncated=False,
                error_code="UPSTREAM_ERROR",
                latency_ms=latency_ms,
            )
        data = response.json()
        return ToolResult(
            status=data.get("status") or "error",
            content=data.get("content") if isinstance(data.get("content"), str) else str(data.get("content") or ""),
            truncated=bool(data.get("truncated")),
            error_code=data.get("error_code"),
            latency_ms=int(data.get("latency_ms") or latency_ms),
        )
