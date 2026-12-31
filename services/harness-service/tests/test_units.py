"""Pure unit tests: limits, guards, message conversion, payload, output, SSE format, identity."""

import inspect
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from starlette.requests import Request

from ai4i_core.exceptions import AuthenticationRequiredError
from app.agent.guards import (
    Guard,
    GuardState,
    check_agent,
    check_llm_limits,
    check_tool_limits,
    check_wall_clock,
    repeat_blocked,
)
from app.agent.messages import (
    args_hash,
    close_dangling_tool_calls,
    from_openai_assistant,
    last_assistant_text,
    to_openai,
)
from app.agent.nodes.tool import claim_call
from app.agent.prompts import build_llm_payload
from app.agent.routing import route_after_llm
from app.clients import ResolvedAgent, ResolvedTool
from app.core import errors
from app.core.errors import LeaseLost, RunCancelled, RunTerminated
from app.core.identity import get_identity
from app.repositories.runs import Totals
from app.runtime.executor import build_output, langgraph_thread_id
from app.runtime.limits import effective_limits
from app.runtime.sse import format_event

LIMITS = {
    "max_steps": 3, "max_tool_calls": 2, "max_input_tokens": 100, "max_output_tokens": 50,
    "max_wall_clock_s": 60, "max_same_call_repeats": 1,
}


def agent(status="active", supports_parallel=True, tools=True, llm=None) -> ResolvedAgent:
    return ResolvedAgent(
        agent_id=str(uuid.uuid4()), tenant_id=1, name="a", status=status, agent_version_id=str(uuid.uuid4()),
        version=1,
        spec={"instructions": "be brief", "llm": llm or {"temperature": 0.1, "max_tokens": 40, "parallel_tool_calls": True}},
        model_service_id="m1", supports_parallel_tool_calls=supports_parallel,
        tools=[ResolvedTool("lookup", "d", {"type": "object"}, "read")] if tools else [],
    )


def state(**totals) -> GuardState:
    return GuardState(
        run_id=uuid.uuid4(), tenant_id=1, agent=agent(), limits=dict(LIMITS),
        deadline=datetime.now(timezone.utc) + timedelta(seconds=60), totals=Totals(**totals),
    )


# ── limits ──────────────────────────────────────────────────────────────────


def test_effective_limits_caps_at_platform_maxima_and_fills_defaults():
    limits = effective_limits({"limits": {"max_steps": 500, "max_wall_clock_s": 9000, "max_tool_calls": 5}})
    assert limits["max_steps"] == 50
    assert limits["max_wall_clock_s"] == 600
    assert limits["max_tool_calls"] == 5
    assert limits["max_same_call_repeats"] == 2
    assert limits["max_output_tokens"] == 20000


# ── guards ──────────────────────────────────────────────────────────────────


def test_llm_guard_max_steps():
    run_state = state(steps=3)
    with pytest.raises(RunTerminated) as exc:
        check_llm_limits(run_state)
    assert exc.value.code == errors.LIMIT_MAX_STEPS
    assert exc.value.status == "failed"
    check_llm_limits(state(steps=2))


@pytest.mark.parametrize("totals", [{"input_tokens": 100}, {"output_tokens": 50}])
def test_llm_guard_tokens(totals):
    run_state = state(**totals)
    with pytest.raises(RunTerminated) as exc:
        check_llm_limits(run_state)
    assert exc.value.code == errors.LIMIT_TOKENS


def test_tool_guard_max_tool_calls():
    run_state = state(tool_calls=2)
    with pytest.raises(RunTerminated) as exc:
        check_tool_limits(run_state)
    assert exc.value.code == errors.LIMIT_MAX_TOOL_CALLS
    check_tool_limits(state(tool_calls=1))


def test_wall_clock_expires_run():
    s = state()
    with pytest.raises(RunTerminated) as exc:
        check_wall_clock(s, s.deadline)
    assert exc.value.status == "expired"
    assert exc.value.code == errors.RUN_EXPIRED


def test_repeat_guard_allows_one_plus_max_repeats():
    s = state()
    key = ("lookup", args_hash({"q": "x"}))
    assert not repeat_blocked(s, key)
    s.call_counts[key] = 1
    assert not repeat_blocked(s, key)
    s.call_counts[key] = 2
    assert repeat_blocked(s, key)


def test_agent_check_codes():
    with pytest.raises(RunTerminated) as exc:
        check_agent(None)
    assert exc.value.code == errors.AGENT_NOT_FOUND
    suspended = agent(status="suspended")
    with pytest.raises(RunTerminated) as exc:
        check_agent(suspended)
    assert exc.value.code == errors.AGENT_SUSPENDED
    check_agent(agent())


class _Store:
    def __init__(self, status):
        self.status = status

    async def run_status(self, run_id):
        return self.status


class _Clients:
    def __init__(self, resolved):
        self.resolved = resolved
        self.calls = 0

    async def resolve_agent(self, *args):
        self.calls += 1
        return self.resolved


async def test_guard_cancelled_and_not_running():
    guard = Guard(state(), _Store("cancelled"), _Clients(agent()), 30)
    with pytest.raises(RunCancelled):
        await guard.check_run()
    guard = Guard(state(), _Store("failed"), _Clients(agent()), 30)
    with pytest.raises(LeaseLost):
        await guard.check_run()


async def test_guard_refreshes_agent_status_at_most_every_interval():
    clock = [100.0]
    clients = _Clients(agent())
    s = state()
    s.agent_checked_at = 100.0
    guard = Guard(s, _Store("running"), clients, 30, clock=lambda: clock[0])
    await guard.check_run()
    assert clients.calls == 0
    clock[0] = 131.0
    await guard.check_run()
    assert clients.calls == 1
    clients.resolved = agent(status="suspended")
    clock[0] = 140.0
    await guard.check_run()  # within the interval: no re-resolve
    clock[0] = 162.0
    with pytest.raises(RunTerminated) as exc:
        await guard.check_run()
    assert exc.value.code == errors.AGENT_SUSPENDED


# ── messages ────────────────────────────────────────────────────────────────


def test_assistant_round_trip_and_invalid_arguments():
    ai = from_openai_assistant({
        "content": None,
        "tool_calls": [
            {"id": "c1", "function": {"name": "lookup", "arguments": '{"q": "x"}'}},
            {"function": {"name": "lookup", "arguments": "not json"}},
        ],
    }, "s3_")
    assert ai.tool_calls[0] == {"id": "s3_c1", "name": "lookup", "args": {"q": "x"}, "type": "tool_call"}
    assert ai.invalid_tool_calls[0]["id"] == "s3_call1"
    out = to_openai([HumanMessage("hi"), ai, ToolMessage(content="r", tool_call_id="s3_c1")], "sys")
    assert out[0] == {"role": "system", "content": "sys"}
    assert [c["id"] for c in out[2]["tool_calls"]] == ["s3_c1", "s3_call1"]
    assert out[2]["content"] is None
    assert out[3] == {"role": "tool", "tool_call_id": "s3_c1", "content": "r"}


def test_route_sends_one_task_per_call():
    ai = from_openai_assistant({"tool_calls": [
        {"id": "a", "function": {"name": "lookup", "arguments": "{}"}},
        {"id": "b", "function": {"name": "lookup", "arguments": "[1]"}},
    ]}, "s1_")
    sends = route_after_llm({"messages": [ai]})
    assert [(s.node, s.arg["call"]["id"], s.arg["invalid"]) for s in sends] == [
        ("tool", "s1_a", False), ("tool", "s1_b", True)]
    assert route_after_llm({"messages": [AIMessage(content="done")]}) == "__end__"


def test_close_dangling_tool_calls():
    ai = AIMessage(content="", tool_calls=[{"id": "1", "name": "x", "args": {}}, {"id": "2", "name": "y", "args": {}}])
    closing = close_dangling_tool_calls([ai, ToolMessage(content="ok", tool_call_id="1")], "ended")
    assert [(m.tool_call_id, m.content) for m in closing] == [("2", "ended")]


def test_args_hash_is_key_order_independent():
    assert args_hash({"a": 1, "b": 2}) == args_hash({"b": 2, "a": 1})


def test_last_assistant_text():
    assert last_assistant_text([HumanMessage("q"), AIMessage("first"), ToolMessage("t", tool_call_id="x"), AIMessage("final")]) == "final"


# ── llm payload ─────────────────────────────────────────────────────────────


def _state(a: ResolvedAgent, **totals) -> GuardState:
    s = state(**totals)
    s.agent = a
    return s


def test_payload_sends_parallel_flag_only_when_model_supports_it():
    p = build_llm_payload(_state(agent()), [HumanMessage("hi")])
    assert p["parallel_tool_calls"] is True
    assert p["tools"][0]["function"]["name"] == "lookup"
    assert p["model"] == "m1"
    assert p["temperature"] == 0.1
    assert p["max_tokens"] == 40
    assert "parallel_tool_calls" not in build_llm_payload(_state(agent(supports_parallel=False)), [])
    no_tools = build_llm_payload(_state(agent(tools=False)), [])
    assert "tools" not in no_tools
    assert "parallel_tool_calls" not in no_tools


def test_payload_max_tokens_bounded_by_remaining_output_budget():
    assert build_llm_payload(_state(agent(), output_tokens=45), [])["max_tokens"] == 5


# ── output / misc ───────────────────────────────────────────────────────────


def test_build_output_with_schema():
    spec = {"output": {"json_schema": {"type": "object", "required": ["n"], "properties": {"n": {"type": "integer"}}}}}
    assert build_output(spec, '{"n": 3}') == {"n": 3}
    for bad in ("not json", '{"n": "x"}'):
        with pytest.raises(RunTerminated) as exc:
            build_output(spec, bad)
        assert exc.value.code == errors.OUTPUT_SCHEMA
    assert build_output({"output": {"json_schema": None}}, "plain") == "plain"


def test_build_output_local_ref_and_external_ref():
    local = {"output": {"json_schema": {"properties": {"n": {"$ref": "#/$defs/i"}}, "$defs": {"i": {"type": "integer"}}}}}
    assert build_output(local, '{"n": 3}') == {"n": 3}
    with pytest.raises(RunTerminated):
        build_output(local, '{"n": "x"}')
    external = {"output": {"json_schema": {"properties": {"n": {"$ref": "file:///etc/passwd"}}}}}
    with pytest.raises(RunTerminated) as exc:
        build_output(external, '{"n": 3}')
    assert exc.value.code == errors.OUTPUT_SCHEMA


def test_sse_format():
    assert format_event(3, "run.started", {"a": 1}) == 'id: 3\nevent: run.started\ndata: {"a":1}\n\n'


def test_langgraph_thread_id():
    tid = uuid.uuid4()
    assert langgraph_thread_id(7, tid) == f"t7:{tid}"


def _request(headers: dict) -> Request:
    return Request({"type": "http", "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]})


def test_identity_headers():
    uid = uuid.uuid4()
    ident = get_identity(_request({"X-Tenant-Id": "4", "X-User-ID": str(uid), "X-API-Key-ID": "9", "X-Tier-ID": "t"}))
    assert (ident.tenant_id, ident.user_id, ident.api_key_id, ident.application_id, ident.tier_id) == (4, uid, 9, None, "t")
    request = _request({})
    with pytest.raises(AuthenticationRequiredError):
        get_identity(request)
    request = _request({"X-Tenant-ID": "abc"})
    with pytest.raises(AuthenticationRequiredError):
        get_identity(request)


@pytest.mark.parametrize(
    "environment, required, expected",
    [
        ("staging", True, True),
        ("production", True, True),
        ("staging", False, False),
        ("development", True, False),
        ("development", False, False),
    ],
)
def test_requires_egress_proxy_honours_environment_and_opt_out(environment, required, expected):
    from app.core.config import Settings

    cfg = Settings(
        _env_file=None,
        environment=environment,
        egress_proxy_required=required,
        llm_base_url="http://llm/api/v1",
        internal_service_token="t",
    )
    assert cfg.requires_egress_proxy is expected


def _egress_settings(environment, **values):
    from app.core.config import Settings

    return Settings(
        _env_file=None,
        environment=environment,
        llm_base_url="http://llm/api/v1",
        internal_service_token="t",
        **values,
    )


def test_startup_refuses_non_local_environment_without_egress_proxy():
    from app.main import check_egress_settings

    egress = _egress_settings("staging")
    with pytest.raises(RuntimeError, match="EGRESS_PROXY_URL is required"):
        check_egress_settings(egress)


def test_startup_opt_out_still_requires_deny_cidrs():
    from app.main import check_egress_settings

    egress = _egress_settings("staging", egress_proxy_required=False)
    with pytest.raises(RuntimeError, match="EGRESS_DENY_CIDRS is required"):
        check_egress_settings(egress)


def test_startup_opt_out_with_deny_cidrs_warns(caplog):
    from app.main import check_egress_settings

    cfg = _egress_settings("staging", egress_proxy_required=False, egress_deny_cidrs="70.0.0.0/16")
    with caplog.at_level("WARNING", logger="app.main"):
        check_egress_settings(cfg)
    assert "EGRESS_PROXY_REQUIRED is false" in caplog.text


@pytest.mark.parametrize(
    "environment, values",
    [
        ("staging", {"egress_proxy_url": "http://egress-proxy:3128"}),
        ("development", {}),
        ("development", {"egress_proxy_required": False}),
    ],
)
def test_startup_egress_check_passes_silently(caplog, environment, values):
    from app.main import check_egress_settings

    with caplog.at_level("WARNING", logger="app.main"):
        check_egress_settings(_egress_settings(environment, **values))
    assert "EGRESS_PROXY" not in caplog.text


# ── tool-call claims under parallel tasks ───────────────────────────────────


def test_claim_call_is_synchronous_so_parallel_tasks_cannot_interleave():
    # Parallel tool tasks share one GuardState; graph state can't hold these
    # counters because sibling tasks only see its updates after all finish.
    # An await inside claim_call would let two tasks pass the same limit check.
    assert not inspect.iscoroutinefunction(claim_call)


def test_claim_call_stops_the_call_over_the_limit_within_one_turn():
    ctx = SimpleNamespace(guard=SimpleNamespace(state=state()))
    assert claim_call(ctx, ("lookup", "a"), retry=False)
    assert claim_call(ctx, ("lookup", "b"), retry=False)
    with pytest.raises(RunTerminated) as stopped:
        claim_call(ctx, ("lookup", "c"), retry=False)
    assert stopped.value.code == errors.LIMIT_MAX_TOOL_CALLS


def test_an_over_long_model_tool_call_id_is_replaced():
    ai = from_openai_assistant({"tool_calls": [
        {"id": "x" * 65, "function": {"name": "lookup", "arguments": "{}"}},
        {"id": "y" * 64, "function": {"name": "lookup", "arguments": "{}"}},
    ]}, "s2_")
    assert [c["id"] for c in ai.tool_calls] == ["s2_call0", "s2_" + "y" * 64]


def test_a_renamed_tool_call_id_never_reuses_an_id_the_model_sent():
    ai = from_openai_assistant({"tool_calls": [
        {"id": i, "function": {"name": "lookup", "arguments": "{}"}} for i in ("a#2", "a", "a")
    ]}, "s1_")
    ids = [c["id"] for c in ai.tool_calls]
    assert len(set(ids)) == 3


def test_a_repeated_model_tool_call_id_gets_a_distinct_call_id():
    ai = from_openai_assistant({"tool_calls": [
        {"id": "call_0", "function": {"name": "lookup", "arguments": "{}"}},
        {"id": "call_0", "function": {"name": "lookup", "arguments": "{}"}},
    ]}, "s1_")
    ids = [c["id"] for c in ai.tool_calls]
    assert ids[0] == "s1_call_0" and len(set(ids)) == 2


# ── Tenant-written JSON Schemas: patterns run within a budget ──


def test_jsonschema_regex_calls_go_through_the_budgeted_engine():
    import jsonschema._keywords
    import jsonschema._utils

    from app.core import json_schema

    assert jsonschema._keywords.re is json_schema._BudgetedRe
    assert jsonschema._utils.re is json_schema._BudgetedRe


_SLOW = "^(?:(a|aa)+b|a+c)$"  # backtracks for minutes on "a" * 60 + "c", which it matches


def _bounded_errors(schema, instance):
    import time

    from app.core.json_schema import schema_errors
    from app.core.limits import SCHEMA_VALIDATION_BUDGET_S

    started = time.monotonic()
    errors = schema_errors(schema, instance)
    assert time.monotonic() - started < SCHEMA_VALIDATION_BUDGET_S + 1
    return [e.message for e in errors]


@pytest.mark.parametrize(
    "schema, instance",
    [
        ({"type": "string", "pattern": _SLOW}, "a" * 60 + "c"),
        # Under ``not`` and in patternProperties a missed match would let the value through.
        ({"type": "string", "not": {"pattern": _SLOW}}, "a" * 60 + "c"),
        ({"type": "object", "patternProperties": {_SLOW: {"type": "integer"}}}, {"a" * 60 + "c": "x"}),
        ({"type": "array", "items": {"type": "string", "pattern": "^(a|aa)+$"}}, ["a" * 60 + "b"] * 50),
    ],
    ids=["pattern", "not-pattern", "pattern-properties", "many-items"],
)
def test_a_backtracking_pattern_is_bounded_and_fails_closed(schema, instance):
    errors = _bounded_errors(schema, instance)
    assert len(errors) == 1 and "took longer than" in errors[0]


def test_an_exponential_schema_is_bounded_and_fails_closed():
    # 2 KB: every level checks the next one twice, 2**30 checks in all.
    defs = {f"l{i}": {"allOf": [{"$ref": f"#/$defs/l{i + 1}"}] * 2} for i in range(30)}
    defs["l30"] = {"type": "string"}
    errors = _bounded_errors({"$defs": defs, "$ref": "#/$defs/l0"}, "x")
    assert len(errors) == 1 and "took longer than" in errors[0]


@pytest.mark.parametrize("pattern", ["s{d+", "[[::]]"])
def test_a_pattern_the_engine_cant_run_fails_the_value(pattern):
    # Python's re accepts these (so check_schema does); the regex engine refuses them.
    errors = _bounded_errors({"type": "string", "pattern": pattern}, "abc")
    assert len(errors) == 1 and "can't be used" in errors[0]


@pytest.mark.parametrize("depth", [150, 900, 5000])
def test_a_too_deeply_nested_value_fails_the_value(depth):
    # Around 900 levels the recursion fails inside a Rust dependency, as a panic rather than RecursionError.
    deep: list = []
    node = deep
    for _ in range(depth):
        node.append([])
        node = node[0]
    schema = {"$defs": {"a": {"type": "array", "items": {"$ref": "#/$defs/a"}}}, "$ref": "#/$defs/a"}
    errors = _bounded_errors(schema, deep)
    assert len(errors) == 1 and "nested more than" in errors[0]


def test_a_schema_error_report_is_cut():
    from app.core.json_schema import describe, schema_errors
    from app.core.limits import SCHEMA_ERROR_MAX_CHARS

    (error,) = schema_errors({"type": "integer"}, "x" * 100_000)
    assert len(describe(error)) == SCHEMA_ERROR_MAX_CHARS


def test_json_nested_too_deeply_to_parse_is_treated_as_invalid_json():
    from app.agent.messages import _parse_arguments
    from app.gateway.services.output_check import output_errors
    from app.runtime.executor import RunTerminated, build_output

    deep = "[" * 100_000 + "]" * 100_000  # json.loads raises RecursionError, not ValueError
    assert _parse_arguments(deep) is None
    assert len(output_errors({"type": "array"}, deep)) == 1  # checked as text: not an array
    with pytest.raises(RunTerminated) as stopped:
        build_output({"output": {"json_schema": {"type": "array"}}}, deep)
    assert stopped.value.code == errors.OUTPUT_SCHEMA


def test_ordinary_patterns_still_match():
    schema = {"type": "string", "pattern": "^[a-z]+$"}
    assert _bounded_errors(schema, "abc") == []
    assert _bounded_errors(schema, "ab1") == ["'ab1' does not match '^[a-z]+$'"]


def test_unique_items_compares_json_values_in_linear_time():
    import time

    from app.core.json_schema import schema_errors

    unique = {"type": "array", "uniqueItems": True}
    assert schema_errors(unique, [{"a": 1, "b": 2}, {"b": 2, "a": 1.0}])
    assert not schema_errors(unique, [True, 1])
    assert not schema_errors(unique, [float("nan"), float("nan")])  # NaN equals nothing
    started = time.monotonic()
    assert not schema_errors(unique, [{"i": i} for i in range(200_000)])
    assert time.monotonic() - started < 5


def test_external_ref_finds_remote_refs_only():
    from app.core.json_schema import external_ref

    assert external_ref({"properties": {"a": {"items": [{"$ref": "https://x/y"}]}}}) == "https://x/y"
    assert external_ref({"$defs": {"a": {}}, "properties": {"a": {"$ref": "#/$defs/a"}}}) is None


def test_startup_refuses_a_portless_egress_allow_host_outside_local():
    from app.main import check_egress_settings

    cfg = _egress_settings(
        "staging", egress_proxy_url="http://egress-proxy:3128", egress_allow_hosts="tools.internal:8102,tools.other"
    )
    with pytest.raises(RuntimeError, match="need a port when ENVIRONMENT='staging': tools.other$"):
        check_egress_settings(cfg)
    check_egress_settings(_egress_settings("development", egress_allow_hosts="tools.internal"))


def test_startup_allows_egress_allow_hosts_with_ports_outside_local(caplog):
    # Staging's demo MCP server is a ClusterIP service reached over http.
    from app.main import check_egress_settings

    cfg = _egress_settings(
        "staging",
        egress_proxy_required=False,
        egress_deny_cidrs="20.0.0.0/16",
        egress_allow_hosts="temp-agent-deploy:8102,temp-agent-deploy.staging.svc.cluster.local:8102",
    )
    with caplog.at_level("WARNING", logger="app.main"):
        check_egress_settings(cfg)
    assert "bypasses the tool egress IP check for: temp-agent-deploy.staging.svc.cluster.local:8102, " \
        "temp-agent-deploy:8102" in caplog.text


def test_environment_is_required(monkeypatch):
    from pydantic import ValidationError

    from app.core.config import Settings

    monkeypatch.delenv("ENVIRONMENT", raising=False)
    with pytest.raises(ValidationError, match="environment"):
        Settings(_env_file=None, llm_base_url="http://llm/api/v1", internal_service_token="t")


async def test_the_app_answers_413_for_a_body_over_the_cap():
    # RequestMiddleware (a BaseHTTPMiddleware) outside the cap would turn its 413 into a 400.
    import httpx

    from app.main import create_app

    app = create_app(_egress_settings("development", max_request_bytes=1024))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://harness") as client:
        body = {"name": "in.acme.crm", "source_type": "openapi", "openapi_doc": {"x": "y" * 4096}}
        declared = await client.post("/api/v1/tool-servers", json=body)

        async def chunks():
            for _ in range(8):
                yield b"x" * 512

        streamed = await client.post("/api/v1/tool-servers", content=chunks(), headers={"Content-Type": "application/json"})
    for response in (declared, streamed):
        assert response.status_code == 413, response.text
        assert response.json()["detail"]["code"] == "PAYLOAD_TOO_LARGE"


def test_span_export_with_kafka_down_does_not_stop_the_service():
    """With KAFKA_ENABLED and no reachable broker, the exporter is created and
    reports a failed export; the producer is retried later, not at startup."""
    from app.core.config import Settings
    from app.core.tracing import KafkaSpanExporter
    from opentelemetry.sdk.trace.export import SpanExportResult

    cfg = Settings(_env_file=None, environment="test", llm_base_url="http://llm.invalid", kafka_server="localhost:1")
    exporter = KafkaSpanExporter(cfg)
    assert exporter.export([]) == SpanExportResult.FAILURE
    assert exporter.producer is None
    exporter.shutdown()


@pytest.mark.parametrize(
    "overrides",
    [{"tool_call_retry_attempts": 0}, {"heartbeat_interval_s": 60.0, "heartbeat_stale_s": 60.0}],
)
def test_settings_that_would_break_runs_are_refused(overrides):
    from pydantic import ValidationError

    from app.core.config import Settings

    with pytest.raises(ValidationError):
        Settings(_env_file=None, environment="test", llm_base_url="http://llm.invalid", **overrides)


def test_service_urls_lose_a_trailing_slash():
    from app.core.config import Settings

    cfg = Settings(_env_file=None, environment="test", llm_base_url="http://llm.test/api/v1/", auth_service_url="http://auth.test/")
    assert (cfg.llm_base_url, cfg.auth_service_url) == ("http://llm.test/api/v1", "http://auth.test")
