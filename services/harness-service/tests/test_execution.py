"""DB-backed execution tests: ReAct loop, guards, repeat guard, budget, output schema."""

import asyncio
import json

import httpx

from app.core import errors
from tests.conftest import SPANS, llm_reply, orig, tool_call

SECRET_ARG = "secret-argument-value"
SECRET_CONTENT = "secret tool output"


async def test_react_loop_with_parallel_tool_turn(harness):
    up = harness.up
    agent = up.add_agent()
    SPANS.clear()

    async def slow_lookup(body):
        await asyncio.sleep(0.2)
        return {"status": "ok", "content": f"{SECRET_CONTENT} {body['arguments']['q']}"}

    up.tool_handlers["lookup"] = slow_lookup
    up.llm_script = [
        llm_reply("checking", [tool_call("c1", "lookup", {"q": SECRET_ARG}), tool_call("c2", "lookup", {"q": "b"})],
                  prompt=20, completion=7),
        llm_reply("final answer", prompt=50, completion=9),
    ]
    created = await harness.start_run(agent)
    row = await harness.run_to_end(created["run_id"])

    assert row.status == "completed", row.error
    assert row.output == "final answer"
    assert (row.input_tokens, row.output_tokens, row.tool_calls, row.steps) == (70, 16, 2, 2)
    assert row.input is None  # input lives in the checkpoint once the graph started
    assert up.tool_max_concurrency == 2  # the two calls of one turn ran concurrently

    run_id = created["run_id"]
    token = f"run-token-{run_id}"
    first, second = up.llm_requests
    assert first["headers"]["authorization"] == f"Bearer {token}"
    assert "traceparent" in first["headers"]
    assert first["body"]["model"] == "test-model"
    assert first["body"]["parallel_tool_calls"] is True
    assert [t["function"]["name"] for t in first["body"]["tools"]] == ["lookup", "create_ticket"]
    assert first["body"]["messages"][0] == {"role": "system", "content": "You are a test agent."}
    tool_msgs = [m for m in second["body"]["messages"] if m["role"] == "tool"]
    assert sorted(orig(m["tool_call_id"]) for m in tool_msgs) == ["c1", "c2"]
    assert all(m["content"].startswith(SECRET_CONTENT) for m in tool_msgs)

    for req in up.tool_requests:
        assert req["body"]["run_id"] == run_id
    mint = up.minted[0]
    assert mint["run_id"] == run_id
    assert mint["tenant_id"] == 1
    assert mint["api_key_id"] == 12
    assert mint["application_id"] == 7
    assert mint["tier_id"] == "gold"
    assert mint["agent_name"] == agent["name"]
    assert mint["ttl_seconds"] <= 60 + 60

    steps = await harness.steps(run_id)
    assert [(s.type, s.status) for s in steps] == [("llm", "ok"), ("tool", "ok"), ("tool", "ok"), ("llm", "ok")]
    assert all(s.span_id for s in steps if s.type == "llm")
    assert steps[1].args_hash
    assert steps[1].exposed_name == "lookup"

    events = await harness.events(run_id)
    types = [e.type for e in events]
    assert types[0] == "run.started"
    assert types[-1] == "run.completed"
    assert types.count("step.tool.started") == 2
    assert types.count("step.tool.completed") == 2
    assert types.count("step.llm.completed") == 2
    assert "message.delta" in types
    assert [e.seq for e in events] == list(range(1, len(events) + 1))
    for e in events:
        if e.type.startswith("step.tool."):
            assert set(e.data) <= {"tool_call_id", "exposed_name", "status", "error_code", "latency_ms"}
            assert SECRET_ARG not in json.dumps(e.data)
            assert SECRET_CONTENT not in json.dumps(e.data)

    spans = SPANS.get_finished_spans()
    root = next(s for s in spans if s.name == f"invoke_agent {agent['name']}")
    chats = [s for s in spans if s.name == "chat test-model"]
    assert root.attributes["gen_ai.agent.invocation.root"] is True
    # The platform attributes the Logs dashboard reads institution and application from.
    assert root.attributes["tenantId"] == "1"
    assert root.attributes["app_id"] == "7"
    assert all(c.attributes["tenantId"] == "1" for c in chats)
    assert root.attributes["ai4i.run_id"] == run_id
    assert root.attributes["ai4i.tenant_id"] == 1
    assert root.attributes["gen_ai.agent.id"] == agent["agent_id"]
    assert root.attributes["gen_ai.agent.version"] == "1"
    assert len(chats) == 2
    assert all(c.parent.span_id == root.context.span_id for c in chats)
    assert sum(c.attributes["gen_ai.usage.input_tokens"] for c in chats) == row.input_tokens
    assert row.trace_id == f"{root.context.trace_id:032x}"
    traceparent = up.llm_requests[0]["headers"]["traceparent"]
    assert traceparent.split("-")[1] == row.trace_id
    # Every outgoing call — including the in-process tool gateway — carries the run's trace id.
    assert {r["headers"]["x-correlation-id"] for r in up.llm_requests} == {row.trace_id}
    tool_spans = [s for s in spans if s.name.startswith("execute_tool ")]
    assert len(tool_spans) == 2
    assert all(f"{s.context.trace_id:032x}" == row.trace_id for s in tool_spans)
    assert all(s.parent.span_id == root.context.span_id for s in tool_spans)
    assert all(s.attributes["correlation_id"] == row.trace_id and s.attributes["tenantId"] == "1" for s in tool_spans)
    flat = json.dumps([dict(s.attributes) for s in spans], default=str)
    assert SECRET_ARG not in flat
    assert SECRET_CONTENT not in flat
    assert "final answer" not in flat


async def test_worker_consumes_stream_and_thread_history(harness):
    up = harness.up
    agent = up.add_agent()
    up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})]), llm_reply("first done")]
    await harness.worker.start()
    created = await harness.start_run(agent)
    row = await harness.wait_terminal(created["run_id"])
    assert row.status == "completed"
    assert await harness.redis.xlen(harness.settings.run_stream) == 0  # acked and deleted

    up.llm_script = [llm_reply("second done")]
    again = await harness.start_run(agent, text="follow up", thread_id=created["thread_id"])
    assert again["thread_id"] == created["thread_id"]
    assert (await harness.wait_terminal(again["run_id"])).status == "completed"
    history = up.llm_requests[-1]["body"]["messages"]
    assert [m["role"] for m in history] == ["system", "user", "assistant", "tool", "assistant", "user"]

    r = await harness.api.get(f"/api/v1/threads/{created['thread_id']}/messages", headers=harness.headers())
    assert r.status_code == 200
    msgs = r.json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "tool", "assistant", "user", "assistant"]
    assert msgs[-1]["content"] == "second done"


async def test_guard_max_steps(harness):
    agent = harness.up.add_agent(limits={"max_steps": 1})
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})])]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert (row.status, row.error["code"]) == ("failed", errors.LIMIT_MAX_STEPS)
    assert len(harness.up.llm_requests) == 1
    assert len(harness.up.tool_requests) == 1
    assert row.steps == 1
    assert row.tool_calls == 1


async def test_guard_max_tool_calls(harness):
    agent = harness.up.add_agent(limits={"max_tool_calls": 1})
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "a"}), tool_call("c2", "lookup", {"q": "b"})])]
    created = await harness.start_run(agent)
    row = await harness.run_to_end(created["run_id"])
    assert (row.status, row.error["code"]) == ("failed", errors.LIMIT_MAX_TOOL_CALLS)
    assert len(harness.up.tool_requests) <= 1
    events = await harness.events(created["run_id"])
    assert events[-1].type == "run.failed"
    assert events[-1].data["error"]["code"] == errors.LIMIT_MAX_TOOL_CALLS


async def test_guard_tokens(harness):
    agent = harness.up.add_agent(limits={"max_output_tokens": 5})
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})], completion=5)]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert (row.status, row.error["code"]) == ("failed", errors.LIMIT_TOKENS)
    assert harness.up.llm_requests[0]["body"]["max_tokens"] == 5


async def test_guard_wall_clock_expires(harness):
    agent = harness.up.add_agent(limits={"max_wall_clock_s": 1})

    async def slow(body):
        await asyncio.sleep(1.2)
        return {"status": "ok", "content": "late"}

    harness.up.tool_handlers["lookup"] = slow
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})])]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert row.status == "expired"
    assert row.error["code"] == errors.RUN_EXPIRED
    assert len(harness.up.llm_requests) == 1


async def test_guard_agent_suspended_via_refresh(harness):
    harness.executor.settings = harness.settings.model_copy(update={"agent_status_refresh_s": 0})
    agent = harness.up.add_agent()

    def suspend_then_ok(body):
        agent["status"] = "suspended"
        return {"status": "ok", "content": "x"}

    harness.up.tool_handlers["lookup"] = suspend_then_ok
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})])]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert (row.status, row.error["code"]) == ("failed", errors.AGENT_SUSPENDED)
    assert len(harness.up.llm_requests) == 1


async def test_a_tool_unavailable_before_the_worker_starts_fails_the_run(harness):
    agent = harness.up.add_agent()
    run = await harness.start_run(agent)
    # Between the API accepting the run and the worker starting it, a bound tool goes back to review.
    agent["unavailable_tools"] = ["'lookup' is draft"]
    row = await harness.run_to_end(run["run_id"])
    assert (row.status, row.error["code"]) == ("failed", errors.AGENT_TOOL_UNAVAILABLE)
    assert "'lookup' is draft" in row.error["message"]
    assert harness.up.llm_requests == []


async def test_a_tool_unavailable_mid_run_is_refused_per_call_not_by_the_refresh(harness):
    # A run already going keeps going: the call itself is refused by the gateway.
    harness.executor.settings = harness.settings.model_copy(update={"agent_status_refresh_s": 0})
    agent = harness.up.add_agent()

    def tool_back_in_review(body):
        agent["unavailable_tools"] = ["'lookup' is draft"]
        return {"status": "error", "content": "The tool is not published.", "error_code": "TOOL_NOT_PUBLISHED"}

    harness.up.tool_handlers["lookup"] = tool_back_in_review
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})]), llm_reply("could not look it up")]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert row.status == "completed"
    assert "TOOL_NOT_PUBLISHED" in json.dumps(harness.up.llm_requests[-1]["body"]["messages"])


async def test_gateway_agent_suspended_ends_run(harness):
    agent = harness.up.add_agent()
    harness.up.tool_handlers["lookup"] = lambda b: {"status": "error", "content": "suspended", "error_code": "AGENT_SUSPENDED"}
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})])]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert (row.status, row.error["code"]) == ("failed", errors.AGENT_SUSPENDED)


async def test_gateway_tool_error_is_fed_back_to_model(harness):
    agent = harness.up.add_agent()
    harness.up.tool_handlers["lookup"] = lambda b: {"status": "error", "content": "q must be set", "error_code": "INVALID_ARGUMENTS"}
    harness.up.llm_script = [
        llm_reply("", [tool_call("c1", "lookup", {}), tool_call("c2", "nope", {})]),
        llm_reply("gave up"),
    ]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert row.status == "completed"
    tool_msgs = {orig(m["tool_call_id"]): m["content"] for m in harness.up.llm_requests[1]["body"]["messages"] if m["role"] == "tool"}
    assert tool_msgs["c1"] == "ERROR INVALID_ARGUMENTS: q must be set"
    assert tool_msgs["c2"].startswith("ERROR TOOL_NOT_BOUND")
    assert len(harness.up.tool_requests) == 1  # unbound name never reaches the gateway


async def test_repeat_guard_returns_error_instead_of_executing(harness):
    agent = harness.up.add_agent(limits={"max_same_call_repeats": 1})
    same = {"q": "same"}
    harness.up.llm_script = [
        llm_reply("", [tool_call("c1", "lookup", same)]),
        llm_reply("", [tool_call("c2", "lookup", same)]),
        llm_reply("", [tool_call("c3", "lookup", same)]),
        llm_reply("stopped repeating"),
    ]
    created = await harness.start_run(agent)
    row = await harness.run_to_end(created["run_id"])
    assert row.status == "completed"
    assert len(harness.up.tool_requests) == 2
    assert row.tool_calls == 2
    last_tool = [m for m in harness.up.llm_requests[3]["body"]["messages"] if m["role"] == "tool"][-1]
    assert orig(last_tool["tool_call_id"]) == "c3"
    assert last_tool["content"].startswith("ERROR LIMIT_REPEAT")
    steps = await harness.steps(created["run_id"])
    assert [s.status for s in steps if s.type == "tool"] == ["ok", "ok", "blocked"]
    assert steps[-2].error_code == errors.LIMIT_REPEAT


async def test_budget_exhausted_ends_run(harness):
    agent = harness.up.add_agent()
    harness.up.llm_script = [httpx.Response(429, json={"error": "BUDGET_EXHAUSTED", "message": "no budget"})]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert (row.status, row.error["code"]) == ("failed", errors.BUDGET_EXHAUSTED)


async def test_llm_upstream_error_ends_run(harness):
    agent = harness.up.add_agent()
    harness.up.llm_script = [httpx.Response(502, json={"detail": {"code": "BAD_GATEWAY"}})]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert (row.status, row.error["code"]) == ("failed", errors.UPSTREAM_ERROR)


async def test_output_schema(harness):
    schema = {"type": "object", "required": ["answer"], "properties": {"answer": {"type": "string"}}}
    agent = harness.up.add_agent(output_schema=schema)
    harness.up.llm_script = [llm_reply('{"answer": "42"}')]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert row.status == "completed"
    assert row.output == {"answer": "42"}

    agent2 = harness.up.add_agent(output_schema=schema)
    harness.up.llm_script = [llm_reply("not json")]
    row = await harness.run_to_end((await harness.start_run(agent2))["run_id"])
    assert (row.status, row.error["code"]) == ("failed", errors.OUTPUT_SCHEMA)


async def test_new_run_closes_calls_left_by_failed_run(harness):
    agent = harness.up.add_agent(limits={"max_tool_calls": 1})
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "a"}), tool_call("c2", "lookup", {"q": "b"})])]
    first = await harness.start_run(agent)
    assert (await harness.run_to_end(first["run_id"])).status == "failed"

    harness.up.llm_script = [llm_reply("recovered")]
    second = await harness.start_run(agent, text="again", thread_id=first["thread_id"])
    assert (await harness.run_to_end(second["run_id"])).status == "completed"
    msgs = harness.up.llm_requests[-1]["body"]["messages"]
    answered = {orig(m["tool_call_id"]) for m in msgs if m["role"] == "tool"}
    assert answered == {"c1", "c2"}
    assert msgs[-1] == {"role": "user", "content": "again"}


async def test_tool_call_ids_reused_across_turns_stay_distinct(harness):
    agent = harness.up.add_agent()
    harness.up.llm_script = [
        llm_reply("", [tool_call("call_0", "create_ticket", {"title": "a"})]),
        llm_reply("", [tool_call("call_0", "create_ticket", {"title": "b"})]),
        llm_reply("two tickets"),
    ]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert row.status == "completed"
    assert len(harness.up.tool_requests) == 2
    ids = [r["body"]["tool_call_id"] for r in harness.up.tool_requests]
    assert len(set(ids)) == 2
    assert all(orig(i) == "call_0" for i in ids)


async def test_gateway_503_is_retried_then_succeeds(harness):
    harness.settings.tool_call_retry_backoff_s = 0
    agent = harness.up.add_agent()
    answers = iter([httpx.Response(503, json={"error_code": "REGISTRY_UNAVAILABLE"}),
                    httpx.Response(503, json={"error_code": "REGISTRY_UNAVAILABLE"})])
    harness.up.tool_handlers["lookup"] = lambda b: next(answers, {"status": "ok", "content": "found"})
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})]), llm_reply("done")]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert row.status == "completed"
    assert len(harness.up.tool_requests) == 3
    tool_msgs = [m["content"] for m in harness.up.llm_requests[1]["body"]["messages"] if m["role"] == "tool"]
    assert tool_msgs == ["found"]


async def test_gateway_unavailable_fails_run(harness):
    harness.settings.tool_call_retry_backoff_s = 0
    agent = harness.up.add_agent()
    harness.up.tool_handlers["lookup"] = lambda b: httpx.Response(503, json={"error_code": "REGISTRY_UNAVAILABLE"})
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})]), llm_reply("unreachable")]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert (row.status, row.error["code"]) == ("failed", errors.TOOL_GATEWAY_UNAVAILABLE)
    assert len(harness.up.tool_requests) == harness.settings.tool_call_retry_attempts


async def test_auth_service_503_is_retried_then_succeeds(harness):
    harness.settings.tool_call_retry_backoff_s = 0
    agent = harness.up.add_agent()
    harness.up.auth_unavailable_calls = 2
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})]), llm_reply("done")]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert row.status == "completed"
    assert harness.up.validate_calls == 3
    assert len(harness.up.tool_requests) == 1
    tool_msgs = [m["content"] for m in harness.up.llm_requests[1]["body"]["messages"] if m["role"] == "tool"]
    assert tool_msgs == ["result of lookup"]


async def test_auth_service_unavailable_fails_run(harness):
    harness.settings.tool_call_retry_backoff_s = 0
    agent = harness.up.add_agent()
    harness.up.auth_unavailable_calls = 10**6
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})]), llm_reply("unreachable")]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert (row.status, row.error["code"]) == ("failed", errors.TOOL_GATEWAY_UNAVAILABLE)
    assert harness.up.validate_calls == harness.settings.tool_call_retry_attempts
    assert harness.up.tool_requests == []


async def test_unexpected_gateway_error_is_returned_to_the_model(harness):
    def boom(b):
        raise RuntimeError("kaboom")

    agent = harness.up.add_agent()
    harness.up.tool_handlers["lookup"] = boom
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})]), llm_reply("recovered")]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert row.status == "completed"
    assert len(harness.up.tool_requests) == 1  # not retried
    tool_msgs = [m["content"] for m in harness.up.llm_requests[1]["body"]["messages"] if m["role"] == "tool"]
    assert tool_msgs == ["ERROR INTERNAL_ERROR: The tool call failed."]


async def test_tool_call_budget_exhausted_ends_run_with_budget_code(harness):
    agent = harness.up.add_agent()
    harness.up.tool_handlers["lookup"] = lambda b: httpx.Response(429, json={"error": "BUDGET_EXHAUSTED"})
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})])]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert (row.status, row.error["code"]) == ("failed", errors.BUDGET_EXHAUSTED)
    assert len(harness.up.tool_requests) == 1  # not retried as an outage


async def test_tool_call_quota_exceeded_ends_run_with_quota_code(harness):
    agent = harness.up.add_agent()
    harness.up.tool_handlers["lookup"] = lambda b: httpx.Response(429, json={"error": "QUOTA_EXCEEDED"})
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})])]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert (row.status, row.error["code"]) == ("failed", errors.QUOTA_EXCEEDED)



async def test_mint_carries_run_start_time(harness):
    agent = harness.up.add_agent()
    harness.up.llm_script = [llm_reply("done")]
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert harness.up.minted[-1]["run_created_at"] == row.created_at.isoformat()


async def test_user_signed_out_ends_run_with_clear_code(harness):
    agent = harness.up.add_agent()
    harness.up.mint_status = 401
    row = await harness.run_to_end((await harness.start_run(agent))["run_id"])
    assert (row.status, row.error["code"]) == ("failed", errors.USER_SESSION_REVOKED)
    assert harness.up.llm_requests == []
