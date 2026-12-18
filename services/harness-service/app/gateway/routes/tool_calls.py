"""POST /internal/v1/tool-calls (impl-contract.md §3.1). Cluster-internal; not routed by APISIX.

``run_tool_call`` is the reusable core: the HTTP route below is a thin wrapper
around it, and ``app.clients.Clients.call_tool`` calls it directly in-process
(same run-token re-validation, same span, same usage record — just no network
hop, since the gateway now lives in this same process).
"""

import logging
import time
from typing import Annotated, Optional

from ai4i_core.context import get_trace_id
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from opentelemetry import propagate, trace
from opentelemetry.context import Context
from opentelemetry.trace import SpanKind, Status, StatusCode
from pydantic import ValidationError

from app.gateway.core import genai_semconv as semconv
from app.gateway.schemas import ToolCallRequest, ToolCallResponse
from app.gateway.services.auth_client import AuthRejected, AuthUnavailable
from app.gateway.services.registry_client import RegistryUnavailable
from app.gateway.services.usage import build_tool_call_record, is_billable
from app.gateway.state import GatewayState, get_state

logger = logging.getLogger(__name__)

# The process-wide TracerProvider is installed once, by harness-service's own
# app.core.tracing.setup_tracing() in the app lifespan — get_tracer() binds to
# whatever provider is active when a span is started, not when this is called.
tracer = trace.get_tracer(__name__)

router = APIRouter()


class ToolCallRejected(Exception):
    """The run token was missing, invalid, or didn't match the body's run_id —
    mirrors the HTTP status/body the (removed) network hop used to return."""

    def __init__(self, status_code: int, body: bytes, media_type: str = "application/json"):
        super().__init__(status_code)
        self.status_code = status_code
        self.body = body
        self.media_type = media_type


async def run_tool_call(
    token: str,
    body: ToolCallRequest,
    state: GatewayState,
    trace_context: Optional[Context] = None,
    correlation_id: Optional[str] = None,
) -> ToolCallResponse:
    """Validates the run token, executes the tool call, and emits its usage
    record. Raises ``ToolCallRejected`` for an invalid/mismatched token
    (401/403) or an unavailable auth-service (503); ``RegistryUnavailable``
    propagates for the caller to map (503, retried for read tools)."""
    started = time.perf_counter()
    started_ns = time.time_ns()

    try:
        identity = await state.validator.validate(token)
    except AuthRejected as exc:
        raise ToolCallRejected(exc.status_code, exc.body, exc.media_type or "application/json") from exc
    except AuthUnavailable as exc:
        raise ToolCallRejected(503, b'{"detail":"Auth service unavailable"}') from exc
    if body.run_id != identity.run_id:
        raise ToolCallRejected(403, b'{"detail":"run_id does not match the run token"}')

    with tracer.start_as_current_span(
        f"{semconv.SPAN_EXECUTE_TOOL} {body.exposed_name}",
        context=trace_context,
        kind=SpanKind.INTERNAL,
        attributes={
            semconv.GEN_AI_OPERATION_NAME: semconv.SPAN_EXECUTE_TOOL,
            semconv.GEN_AI_TOOL_NAME: body.exposed_name,
            semconv.GEN_AI_TOOL_CALL_ID: body.tool_call_id,
            semconv.GEN_AI_AGENT_ID: identity.agent_id,
            semconv.AI4I_RUN_ID: identity.run_id,
            semconv.AI4I_TENANT_ID: identity.tenant_id,
        },
    ) as span:
        span_context = span.get_span_context()
        correlation_id = correlation_id or get_trace_id() or f"{span_context.trace_id:032x}"
        span.set_attribute(semconv.CORRELATION_ID, correlation_id)
        span.set_attribute(semconv.PLATFORM_TENANT_ID, str(identity.tenant_id))
        if identity.application_id is not None:
            span.set_attribute(semconv.PLATFORM_APP_ID, str(identity.application_id))
        try:
            result = await state.executor.execute(identity, body)
        except RegistryUnavailable:
            span.set_attribute(semconv.ERROR_TYPE, "REGISTRY_UNAVAILABLE")
            span.set_status(Status(StatusCode.ERROR))
            raise
        response = result.response
        response.latency_ms = int((time.perf_counter() - started) * 1000)
        if result.tool_version_id:
            span.set_attribute(semconv.AI4I_TOOL_VERSION_ID, result.tool_version_id)
        if response.error_code:
            span.set_attribute(semconv.ERROR_TYPE, response.error_code)
            span.set_status(Status(StatusCode.ERROR))

    if is_billable(response):
        state.usage.emit(
            build_tool_call_record(
                identity,
                body,
                response,
                correlation_id=correlation_id,
                trace_id=span_context.trace_id,
                # The record is exported to the same topic as the execute_tool
                # span, so it gets its own id, as that span's child.
                span_id=None,
                parent_span_id=span_context.span_id,
                tool_id=result.tool_id,
                tool_version_id=result.tool_version_id,
                start_time_ns=started_ns,
                end_time_ns=time.time_ns(),
                service_name=state.settings.service_name,
            )
        )

    logger.info(
        "tool call completed",
        extra={
            "context": {
                "tenant_id": identity.tenant_id,
                "run_id": identity.run_id,
                "agent_id": identity.agent_id,
                "tool_call_id": body.tool_call_id,
                "exposed_name": body.exposed_name,
                "tool_version_id": result.tool_version_id,
                "status": response.status,
                "error_code": response.error_code,
                "truncated": response.truncated,
                "latency_ms": response.latency_ms,
            }
        },
    )
    return response


@router.post(
    "/internal/v1/tool-calls",
    response_model=ToolCallResponse,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": ToolCallRequest.model_json_schema()}},
        }
    },
)
async def execute_tool_call(request: Request, state: Annotated[GatewayState, Depends(get_state)]) -> Response:
    # Authenticate before reading the body, so unauthenticated callers learn nothing from validation.
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        return JSONResponse(status_code=401, content={"detail": "Missing bearer token"})

    try:
        body = ToolCallRequest.model_validate_json(await request.body())
    except ValidationError as exc:
        return JSONResponse(
            status_code=422,
            content={"detail": exc.errors(include_url=False, include_input=False, include_context=False)},
        )

    try:
        response = await run_tool_call(token, body, state, trace_context=propagate.extract(request.headers))
    except ToolCallRejected as exc:
        return Response(content=exc.body, status_code=exc.status_code, media_type=exc.media_type)
    except RegistryUnavailable:
        return JSONResponse(
            status_code=503,
            content={"error_code": "REGISTRY_UNAVAILABLE", "message": "The tool registry is unavailable."},
        )
    return JSONResponse(status_code=200, content=response.model_dump())
