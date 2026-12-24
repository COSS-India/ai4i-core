"""tool_call usage events (design.md §9): one per call that reached the upstream."""

import logging

import pytest

from app.gateway.services.usage import UsageEmitter
from tests.gateway.conftest import (
    AGENT_ID,
    AGENT_VERSION_ID,
    RUN_ID,
    RUN_TOKEN,
    SPAN_EXPORTER,
    TENANT_ID,
    FakeKafkaProducer,
    make_binding,
    openapi_binding,
)

TIER_ID = "77777777-7777-7777-7777-777777777777"


@pytest.fixture
def billed_auth(env):
    env.internal.auth_headers.update(
        {"X-Application-ID": "12", "X-API-Key-ID": "34", "X-Tier-ID": TIER_ID, "X-User-ID": "5"}
    )
    return env


async def test_ok_call_emits_one_event(billed_auth):
    env = billed_auth
    binding = make_binding()
    env.internal.bindings["say"] = binding
    resp = await env.call("say", {"text": "hi"}, tool_call_id="call-9")
    assert resp.json()["status"] == "ok"

    (record,) = await env.usage_records()
    (topic, _), = env.kafka.sent
    assert topic == "kafka-topic-otel-trace"
    assert record["name"] == "tool-call"
    attrs = record["attributes"]
    assert attrs == {
        "correlation_id": resp.headers["x-correlation-id"],
        "tenantId": str(TENANT_ID),
        "authType": "run",
        "task_type": "tool_call",
        "input_tokens": 1,
        "output_tokens": 0,
        "status": "ok",
        "api_key_id": 34,
        "app_id": 12,
        "tier_id": TIER_ID,
        "userId": "5",
        "ai4i.run_id": RUN_ID,
        "gen_ai.agent.id": AGENT_ID,
        "ai4i.agent_version_id": AGENT_VERSION_ID,
        "ai4i.tool_id": binding["tool_id"],
        "gen_ai.tool.name": "say",
        "gen_ai.tool.call.id": "call-9",
    }
    assert record["context"]["trace_id"] == attrs["correlation_id"]
    assert record["context"]["span_id"].startswith("0x")
    assert record["context"]["span_id"] != "0x" + "0" * 16
    assert 0 < record["start_time"] <= record["end_time"]


@pytest.mark.parametrize(
    ("binding", "args", "error_code"),
    [
        (make_binding(upstream_name="fail"), {"text": "x"}, "UPSTREAM_ERROR"),
        (make_binding(upstream_name="slow", timeout_ms=200), {"text": "x"}, "UPSTREAM_TIMEOUT"),
        (openapi_binding("/fail"), {}, "UPSTREAM_ERROR"),
    ],
)
async def test_upstream_failures_are_billed(env, binding, args, error_code):
    env.internal.bindings["t"] = binding
    assert (await env.call("t", args)).json()["error_code"] == error_code
    (record,) = await env.usage_records()
    assert record["attributes"]["status"] == "error"
    assert record["attributes"]["error_code"] == error_code
    assert record["status"]["status_code"] == "StatusCode.ERROR"


@pytest.mark.parametrize(
    ("binding", "args", "error_code"),
    [
        (None, {"text": "x"}, "TOOL_NOT_BOUND"),
        (make_binding(), {"text": 5}, "INVALID_ARGUMENTS"),
        (make_binding(tool_status="draft"), {"text": "x"}, "TOOL_NOT_PUBLISHED"),
        (make_binding(server={"auth_header": "X-Api-Key"}), {"text": "x"}, "TOOL_CREDENTIAL_MISSING"),
        (make_binding(server={"status": "suspended"}), {"text": "x"}, "TOOL_SUSPENDED"),
        (make_binding(server={"endpoint_url": "https://10.0.0.8/mcp"}), {"text": "x"}, "EGRESS_DENIED"),
        (make_binding(server={"endpoint_url": "https://down.tools.test/mcp"}), {"text": "x"}, "UPSTREAM_UNREACHABLE"),
        (make_binding(server={"endpoint_url": "https://proxy-down.tools.test/mcp"}), {"text": "x"}, "UPSTREAM_UNREACHABLE"),
        (
            make_binding(
                upstream_name="op", input_schema={"type": "object"},
                http_binding={"method": "GET", "base_url": "https://down.tools.test", "path": "/ok", "params": {},
                              "body": False},
                server={"source_type": "openapi", "endpoint_url": "https://down.tools.test", "protocol_version": None},
            ),
            {},
            "UPSTREAM_UNREACHABLE",
        ),
    ],
)
async def test_calls_refused_before_the_upstream_are_not_billed(env, binding, args, error_code):
    if binding is not None:
        env.internal.bindings["t"] = binding
    assert (await env.call("t", args)).json()["error_code"] == error_code
    assert await env.usage_records() == []


async def test_a_tool_no_longer_shared_is_not_billed(env):
    env.internal.bindings["t"] = make_binding()
    env.internal.not_shared.add("t")
    assert (await env.call("t", {"text": "x"})).json()["error_code"] == "TOOL_NOT_SHARED"
    assert await env.usage_records() == []


async def test_auth_rejection_is_not_billed(env):
    env.internal.bindings["say"] = make_binding()
    env.internal.auth_status = 401
    assert (await env.call("say", {"text": "hi"})).status_code == 401
    assert await env.usage_records() == []


async def test_run_id_mismatch_is_not_billed(env):
    env.internal.bindings["say"] = make_binding()
    assert (await env.call("say", {"text": "hi"}, run_id="other")).status_code == 403
    assert await env.usage_records() == []


async def test_identity_without_api_key_omits_billing_ids(env):
    env.internal.bindings["say"] = make_binding()
    await env.call("say", {"text": "hi"})
    (record,) = await env.usage_records()
    for key in ("api_key_id", "app_id", "tier_id", "userId", "error_code"):
        assert key not in record["attributes"]


async def test_kafka_failure_does_not_fail_the_call(env, caplog):
    env.kafka.fail = True
    env.internal.bindings["say"] = make_binding()
    with caplog.at_level(logging.ERROR, logger="app.services.usage"):
        resp = await env.call("say", {"text": "hi"})
        assert await env.usage_records() == []
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"
    assert any("not published" in r.getMessage() for r in caplog.records)


async def test_no_producer_means_no_event(env):
    env.state.usage._producer = None
    env.internal.bindings["say"] = make_binding()
    assert (await env.call("say", {"text": "hi"})).json()["status"] == "ok"
    assert env.kafka.sent == []


@pytest.mark.parametrize(
    "code", ["TOOL_MISCONFIGURED", "TOOL_RUNNER_UNAVAILABLE", "INTERNAL_ERROR", "UPSTREAM_UNREACHABLE"]
)
def test_calls_that_failed_in_the_platform_are_not_billable(code):
    from app.gateway.schemas import ToolCallResponse
    from app.gateway.services.usage import is_billable

    resp = ToolCallResponse(status="error", content="The tool did not run.", truncated=False,
                            error_code=code, latency_ms=0)
    assert not is_billable(resp)


async def test_record_joins_the_runtime_trace(billed_auth):
    env = billed_auth
    env.internal.bindings["say"] = make_binding()
    trace_id, parent = "93a45cacf466199842b9aa4cd8870abe", "c658dc78e1b59e28"
    resp = await env.client.post(
        "/internal/v1/tool-calls",
        json={"run_id": RUN_ID, "tool_call_id": "c1", "exposed_name": "say", "arguments": {"text": "hi"}},
        headers={"Authorization": f"Bearer {RUN_TOKEN}", "X-Correlation-ID": trace_id,
                 "traceparent": f"00-{trace_id}-{parent}-01"},
    )
    assert resp.json()["status"] == "ok"
    (record,) = await env.usage_records()
    assert record["context"]["trace_id"] == trace_id
    assert record["context"]["otel_trace_id"] == f"0x{trace_id}"
    # Child of the execute_tool span (itself a child of the runtime's span), with its
    # own id: both reach traces-*, so a shared id would duplicate the span there.
    (span,) = [s for s in SPAN_EXPORTER.get_finished_spans()
               if s.name.startswith("execute_tool") and s.context.trace_id == int(trace_id, 16)]
    assert span.parent.span_id == int(parent, 16)
    assert record["context"]["parent_span_id"] == f"0x{span.context.span_id:016x}"
    assert record["context"]["span_id"] != f"0x{span.context.span_id:016x}"


async def test_producer_unavailable_at_startup_is_retried_and_drops_are_logged(caplog):
    """Kafka down when the gateway starts must not leave tool calls unbilled for the process lifetime."""
    producer = FakeKafkaProducer()
    attempts: list[float] = []
    now = [100.0]

    def connect():
        attempts.append(now[0])
        return producer if len(attempts) > 1 else None

    emitter = UsageEmitter(None, "topic", connect=connect, reconnect_interval_s=30, clock=lambda: now[0])
    assert emitter.enabled
    with caplog.at_level(logging.ERROR, logger="app.services.usage"):
        emitter.emit({"attributes": {}, "n": 1})
        await emitter.flush()
        now[0] += 10  # inside the retry interval: dropped and logged, no new attempt
        emitter.emit({"attributes": {}, "n": 2})
        await emitter.flush()
    assert attempts == [100.0]
    assert producer.sent == []
    assert sum("not published" in r.getMessage() for r in caplog.records) == 2

    now[0] += 30
    emitter.emit({"attributes": {}, "n": 3})
    await emitter.flush()
    emitter.emit({"attributes": {}, "n": 4})
    await emitter.flush()
    assert attempts == [100.0, 140.0]
    assert [v["n"] for _, v in producer.sent] == [3, 4]


async def test_an_output_that_breaks_the_output_schema_is_billed(billed_auth):
    # The upstream was called and answered; only the answer was wrong.
    env = billed_auth
    env.internal.bindings["say"] = make_binding(output_schema={"type": "object"})
    assert (await env.call("say", {"text": "hi"})).json()["error_code"] == "OUTPUT_SCHEMA_MISMATCH"
    (record,) = await env.usage_records()
    assert record["attributes"]["error_code"] == "OUTPUT_SCHEMA_MISMATCH"
