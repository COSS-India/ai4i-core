"""
OpenTelemetry span helpers for the inference pipeline.

Provides a shared tracer instance and utilities for creating named spans
with context attributes (userId, tenantId) from ai4i_core.context.
"""

import time
import logging
from contextlib import asynccontextmanager, contextmanager

from opentelemetry import trace, context as otel_context
from opentelemetry.trace import StatusCode

from trace.request_tags import METADATA_ATTR, get_request_tag_attributes
from trace.run_identity import get_run_identity_attributes, get_run_parent_context, run_metadata_entries

logger = logging.getLogger(__name__)

# Shared tracer for the inference service
tracer = trace.get_tracer("inference-service")


def get_context_attributes() -> dict:
    """
    Resolve userId, tenantId, and the request correlation ID for span attributes
    from ai4i_core ContextVars.

    RequestMiddleware (ai4i_core.logging) populates these contextvars from the
    gateway-injected headers before handlers run; contextvars propagate into the
    handler task, so they are the single source of truth — no header re-reading.

    correlation_id must be captured here (request context) and stored as a span
    attribute so that KafkaSpanExporter can read it from the span later on the
    background exporter thread, where get_trace_id() would return None.

    Returns dict with available values (skips None).
    """
    attrs = {}
    try:
        from ai4i_core.context import (
            get_user_id, get_tenant_id, get_trace_id, get_auth_type, get_api_key_id, get_tier_id,
            get_application_id,
        )
        user_id = get_user_id()
        tenant_id = get_tenant_id()
        correlation_id = get_trace_id()
        auth_type = get_auth_type()
        api_key_id = get_api_key_id()
        tier_id = get_tier_id()
        application_id = get_application_id()
        if user_id:
            attrs["userId"] = user_id
        if tenant_id:
            attrs["tenantId"] = tenant_id
        if correlation_id:
            attrs["correlation_id"] = correlation_id
        if auth_type:
            attrs["authType"] = auth_type
        if api_key_id:
            attrs["api_key_id"] = api_key_id
        if tier_id:
            attrs["tier_id"] = tier_id
        if application_id:
            attrs["app_id"] = application_id
    except Exception as e:
        logger.debug(f"Could not read context attributes: {e}")
    # Caller tags (enduser.id, metadata_kv) set by the LLM route; empty for every
    # other request. Their names can't collide with the keys above.
    attrs.update(get_request_tag_attributes())
    # Run identity for run-token requests only (trace/run_identity.py): the
    # billing consumer copies it into usage_events.metadata, and orch_agent /
    # orch_agent_id / orch_run_id join the caller's metadata entries for the
    # Logs dashboard.
    run_attrs = get_run_identity_attributes()
    attrs.update(run_attrs)
    platform_metadata = run_metadata_entries(run_attrs)
    if platform_metadata:
        attrs[METADATA_ATTR] = [*attrs.get(METADATA_ATTR, []), *platform_metadata]
    return attrs


def get_endpoint_path() -> str:
    """Read endpoint_path from ai4i_core ContextVars."""
    try:
        from ai4i_core.context import get_endpoint_path as _get_ep
        return _get_ep() or ""
    except Exception:
        return ""


def compute_total_time_ms(start_time: float) -> float:
    """Compute elapsed time in milliseconds from a time.time() start."""
    return round((time.time() - start_time) * 1000, 2)


def _failure_status_code(exc: Exception, status_for) -> int:
    """Map an exception to an HTTP status code for classify_status spans."""
    if status_for is not None:
        return status_for(exc)
    return 400 if isinstance(exc, ValueError) else 500


@contextmanager
def traced_span(
    span_name: str,
    *,
    root: bool = False,
    classify_status: bool = False,
    mark_ok: bool = True,
    error_attrs=None,
    status_for=None,
    start_time: "float | None" = None,
):
    """
    THE span-lifecycle primitive: opens a span, captures start_time, yields a
    mutable attrs dict for the caller to enrich, and finalizes with
    total_time_ms plus success/error status. Every traced section (request,
    model, ai-inference) goes through here — never hand-roll
    `start_time = time.time()` + finalize again.

    Args:
        root: start with an empty otel context (parentID=null root span)
        classify_status: add status/status_code attrs (200 ok; 400 for
            ValueError, else 500 on failure)
        mark_ok: set OTel StatusCode.OK on success (request/model spans do;
            ai-inference historically leaves it UNSET — kept for exporter
            output parity)
        error_attrs: optional fn(attrs, exc) -> attrs to reshape the
            collected attrs on failure (e.g. zero token counts)
        status_for: optional fn(exc) -> int giving the failure status_code
            (with classify_status) instead of 400 for ValueError, else 500 —
            the Triton "request" span passes http_status_for so it records
            the HTTP status the client got
        start_time: an earlier time.time() to measure from, for a span that
            can only be opened after the work it covers began (the LLM
            streaming spans open once the stream's first line is in)
    """
    start_time = time.time() if start_time is None else start_time
    # A root span starts a new trace, except in an agent run, where it continues
    # the runtime's trace (traceparent, trusted only with X-Auth-Type: run).
    context = (get_run_parent_context() or otel_context.Context()) if root else None
    with tracer.start_as_current_span(
        span_name, context=context, start_time=int(start_time * 1_000_000_000)
    ) as span:
        attrs: dict = {}
        try:
            yield attrs
        except Exception as e:
            if error_attrs is not None:
                attrs = error_attrs(attrs, e)
            attrs["total_time_ms"] = compute_total_time_ms(start_time)
            if classify_status:
                attrs["status"] = "failure"
                attrs["status_code"] = _failure_status_code(e, status_for)
            finalize_span(span, attrs, error=e)
            raise
        else:
            attrs["total_time_ms"] = compute_total_time_ms(start_time)
            if classify_status:
                attrs.setdefault("status", "success")
                attrs.setdefault("status_code", 200)
            finalize_span(span, attrs, ok=mark_ok)


def finalize_span(span, attributes: dict, *, error=None, ok: bool = False) -> None:
    """
    Set attributes on a span and record its status.
    Single helper for the request/model/ai-inference span finalization.
    """
    error_description = attributes.pop("_error_description", None)
    for key, value in attributes.items():
        span.set_attribute(key, value)
    if error is not None:
        span.set_status(StatusCode.ERROR, str(error))
    elif error_description is not None:
        span.set_status(StatusCode.ERROR, error_description)
    elif ok:
        span.set_status(StatusCode.OK)



def record_rejected_request(request, status_code: int, description: "str | None" = None) -> None:
    """A finished "request" span for a request rejected before its route ran
    (e.g. a body that fails validation), which otherwise leaves no span. The
    billing consumer writes each API-key request's usage_events row from its
    request span, and the Usage Dashboard counts this one as failed —
    Prometheus already did, from ObservabilityMiddleware."""
    with traced_span("request", root=True, classify_status=True, mark_ok=False) as attrs:
        attrs["url"] = request.url.path
        attrs["method"] = request.method
        attrs.update(get_context_attributes())
        attrs["status"] = "failure"
        attrs["status_code"] = status_code
        if description is not None:
            attrs["_error_description"] = description


@asynccontextmanager
async def traced_inference(
    payload: dict, task_name: str, logger_: logging.Logger, start_time: "float | None" = None
):
    """
    The 'ai-inference' span around an inference call, built on traced_span.

    Yields a mutable attrs dict pre-seeded with input_type; the wrapped code
    fills in input_tokens / output_tokens / output_type as they become known
    (LLM calls also set cached_input_tokens, the cached part of input_tokens).
    On failure token counts are zeroed and the error is logged with traceback.

    Single definition shared by the base run_inference and TTS's override —
    keep span attribute changes here only.
    """
    from trace.span_attributes import get_input_type

    def _zero_tokens(attrs, exc):
        logger_.error(f"{task_name}: inference failed: {exc}", exc_info=True)
        attrs["input_tokens"] = 0
        attrs["output_tokens"] = 0
        attrs["cached_input_tokens"] = 0
        return attrs

    with traced_span(
        "ai-inference", classify_status=True, mark_ok=False, error_attrs=_zero_tokens,
        start_time=start_time,
    ) as attrs:
        # Seed correlation_id (and tenantId/authType) so KafkaSpanExporter uses
        # the same context.trace_id as the sibling request/model spans.  Without
        # this the ai-inference span lands in OpenSearch under the raw OTel trace
        # ID (0x…) rather than the correlation ID, making it invisible in the UI.
        attrs.update(get_context_attributes())
        attrs.update({
            "input_type": get_input_type(payload),
            "output_type": "unknown",
            "input_tokens": 0,
            "output_tokens": 0,
            "cached_input_tokens": 0,
            # For trace/observability only — the PPU consumer's LLM/non-LLM
            # billing decision reads mm_services.task_type instead (via
            # get_service_pricing), not this span attribute.
            "task_type": task_name.lower(),
        })
        yield attrs
