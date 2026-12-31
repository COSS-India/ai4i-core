"""Tool-call usage events for pay-per-use (design.md §9).

One record per billable tool call goes to the topic the billing consumer
(kafka-consumers payperuse_consumer) reads, in the span-record shape the
inference-service exporter writes there. Sending is fire-and-forget on a
worker thread: a slow or unreachable broker never delays or fails a tool call.
"""

import asyncio
import logging
import secrets
import threading
import time
from typing import Any, Callable, Optional

from app.core import errors as ec
from app.core import semconv
from app.gateway.schemas import ToolCallRequest, ToolCallResponse
from app.gateway.services.auth_client import RunIdentity

logger = logging.getLogger(__name__)

# The record's name; payperuse_consumer bills records with this name.
TOOL_CALL_RECORD = "tool-call"
TOOL_CALL_INFERENCE_TYPE = "tool_call"

# Billed: calls that reached the upstream, whatever it answered. Calls the
# gateway refused before that (TOOL_NOT_BOUND, TOOL_NOT_SHARED, TOOL_NOT_PUBLISHED,
# TOOL_CREDENTIAL_MISSING, TOOL_SUSPENDED, AGENT_SUSPENDED,
# AGENT_VERSION_NOT_PUBLISHED, INVALID_ARGUMENTS, EGRESS_DENIED, UPSTREAM_UNREACHABLE) cost the tenant
# nothing upstream and are not billed, nor are calls that failed in the platform
# (TOOL_RUNNER_UNAVAILABLE, INTERNAL_ERROR). An output that breaks the output schema
# came from the upstream, so it is billed.
_BILLABLE_ERROR_CODES = frozenset({None, ec.UPSTREAM_ERROR, ec.UPSTREAM_TIMEOUT, ec.OUTPUT_SCHEMA_MISMATCH})


def is_billable(response: ToolCallResponse) -> bool:
    return response.error_code in _BILLABLE_ERROR_CODES


def build_tool_call_record(
    identity: RunIdentity,
    request: ToolCallRequest,
    response: ToolCallResponse,
    *,
    correlation_id: str,
    trace_id: int,
    span_id: Optional[int],
    parent_span_id: Optional[int],
    tool_id: Optional[str],
    start_time_ns: int,
    end_time_ns: int,
    service_name: str,
) -> dict[str, Any]:
    """The usage record for one tool call; attribute names follow the
    inference-service spans the consumer already reads."""
    attributes: dict[str, Any] = {
        "correlation_id": correlation_id,
        "tenantId": str(identity.tenant_id),
        "authType": "run",
        "task_type": TOOL_CALL_INFERENCE_TYPE,
        "input_tokens": 1,
        "output_tokens": 0,
        "status": response.status,
        semconv.ATTR_RUN_ID: identity.run_id,
        semconv.ATTR_AGENT_ID: identity.agent_id,
        semconv.ATTR_AGENT_VERSION_ID: identity.agent_version_id,
        semconv.ATTR_TOOL_NAME: request.exposed_name,
        semconv.ATTR_TOOL_CALL_ID: request.tool_call_id,
    }
    optional = {
        "api_key_id": identity.api_key_id,
        "app_id": identity.application_id,
        "tier_id": identity.tier_id,
        "userId": identity.user_id,
        "error_code": response.error_code,
        semconv.ATTR_TOOL_ID: tool_id,
    }
    attributes.update({k: v for k, v in optional.items() if v is not None})
    return {
        "name": TOOL_CALL_RECORD,
        "context": {
            "trace_id": correlation_id,
            "otel_trace_id": f"0x{trace_id:032x}",
            "span_id": f"0x{span_id or secrets.randbits(64) or 1:016x}",
            # The execute_tool span of the call.
            "parent_span_id": f"0x{parent_span_id:016x}" if parent_span_id else None,
        },
        "kind": "SpanKind.INTERNAL",
        "start_time": start_time_ns,
        "end_time": end_time_ns,
        "attributes": attributes,
        "status": {
            "status_code": "StatusCode.OK" if response.status == "ok" else "StatusCode.ERROR",
            "description": None,
        },
        "service_name": service_name,
    }


class UsageEmitter:
    """Hands records to a kafka-python producer; does nothing without one.

    ``connect`` (Kafka enabled) returns a producer or None. While there is none —
    the broker was down at startup, say — each send retries it at most every
    ``reconnect_interval_s`` on the worker thread, and a record sent without a
    producer is logged as not published.
    """

    def __init__(
        self,
        producer: Optional[Any],
        topic: str,
        connect: Optional[Callable[[], Optional[Any]]] = None,
        reconnect_interval_s: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._producer = producer
        self._topic = topic
        self._connect = connect
        self._reconnect_interval_s = reconnect_interval_s
        self._clock = clock
        self._next_connect_at = 0.0
        self._connect_lock = threading.Lock()
        self._pending: set[asyncio.Future] = set()

    @property
    def enabled(self) -> bool:
        return self._producer is not None or self._connect is not None

    def emit(self, record: dict[str, Any]) -> None:
        """Never raises and never waits for the broker."""
        if not self.enabled:
            return
        try:
            future = asyncio.get_running_loop().run_in_executor(None, self._send, record)
        except Exception as exc:
            _log_failure(record, exc)
            return
        self._pending.add(future)
        future.add_done_callback(self._pending.discard)

    def _current_producer(self) -> Optional[Any]:
        if self._producer is not None or self._connect is None:
            return self._producer
        with self._connect_lock:
            if self._producer is None and self._clock() >= self._next_connect_at:
                self._next_connect_at = self._clock() + self._reconnect_interval_s
                self._producer = self._connect()
        return self._producer

    def _send(self, record: dict[str, Any]) -> None:
        # Runs on a worker thread: send() blocks up to max_block_ms when the broker is down.
        try:
            producer = self._current_producer()
            if producer is None:
                _log_failure(record, ConnectionError("Kafka producer unavailable"))
                return
            sent = producer.send(self._topic, value=record)
            sent.add_errback(lambda exc: _log_failure(record, exc))
        except Exception as exc:
            _log_failure(record, exc)

    async def flush(self) -> None:
        """Wait for sends already handed to worker threads (shutdown, tests)."""
        if self._pending:
            await asyncio.gather(*list(self._pending), return_exceptions=True)


def _log_failure(record: dict[str, Any], exc: BaseException) -> None:
    attrs = record.get("attributes", {})
    logger.error(
        "tool_call usage event not published — the call is not billed",
        extra={
            "context": {
                "event": "ppu.tool_call.publish_failed",
                "error": type(exc).__name__,
                "tenant_id": attrs.get("tenantId"),
                "run_id": attrs.get(semconv.ATTR_RUN_ID),
                "correlation_id": attrs.get("correlation_id"),
            }
        },
    )
