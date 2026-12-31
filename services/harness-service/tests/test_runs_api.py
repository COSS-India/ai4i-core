"""DB-backed API tests: identity, tenant isolation, idempotency, THREAD_BUSY, cancel, SSE."""

import asyncio
import uuid

import pytest

from app.core import errors
from tests.conftest import llm_reply, tool_call


def parse_sse(text: str) -> list[dict]:
    events = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if not line.startswith(":"))
        if fields:
            events.append(fields)
    return events


async def test_missing_tenant_header_is_401(harness):
    agent = harness.up.add_agent()
    r = await harness.api.post("/api/v1/runs", json={"agent_id": agent["agent_id"], "input": {"messages": [{"role": "user", "content": "x"}]}})
    assert r.status_code == 401
    r = await harness.api.get(f"/api/v1/runs/{uuid.uuid4()}")
    assert r.status_code == 401


async def test_unknown_or_foreign_agent_is_404(harness):
    agent = harness.up.add_agent(tenant_id=2)
    body = {"agent_id": agent["agent_id"], "input": {"messages": [{"role": "user", "content": "x"}]}}
    r = await harness.api.post("/api/v1/runs", json=body, headers=harness.headers(1))
    assert r.status_code == 404
    assert r.json()["detail"]["code"] == errors.AGENT_NOT_FOUND
    r = await harness.api.post("/api/v1/runs", json={**body, "version": 3}, headers=harness.headers(1))
    assert r.status_code == 404
    assert r.json()["detail"]["code"] == errors.AGENT_VERSION_NOT_PUBLISHED


async def test_suspended_agent_rejects_new_runs(harness):
    agent = harness.up.add_agent(status="suspended")
    body = {"agent_id": agent["agent_id"], "input": {"messages": [{"role": "user", "content": "x"}]}}
    r = await harness.api.post("/api/v1/runs", json=body, headers=harness.headers(1))
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == errors.AGENT_SUSPENDED


async def test_an_agent_with_an_unavailable_tool_rejects_new_runs(harness):
    agent = harness.up.add_agent(unavailable_tools=["'create_ticket' is draft"])
    body = {"agent_id": agent["agent_id"], "input": {"messages": [{"role": "user", "content": "x"}]}}
    r = await harness.api.post("/api/v1/runs", json=body, headers=harness.headers(1))
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == errors.AGENT_TOOL_UNAVAILABLE
    assert "'create_ticket' is draft" in detail["message"]
    assert harness.up.minted == []


async def test_unknown_thread_is_404(harness):
    agent = harness.up.add_agent()
    r = await harness.api.post(
        "/api/v1/runs",
        json={"agent_id": agent["agent_id"], "thread_id": str(uuid.uuid4()),
              "input": {"messages": [{"role": "user", "content": "x"}]}},
        headers=harness.headers(),
    )
    assert r.status_code == 404
    assert r.json()["detail"]["code"] == "NOT_FOUND"


async def test_tenant_isolation_404_on_every_read(harness):
    agent = harness.up.add_agent(tenant_id=1)
    created = await harness.start_run(agent)
    await harness.run_to_end(created["run_id"])
    other = harness.headers(2)
    run_id, thread_id = created["run_id"], created["thread_id"]
    assert (await harness.api.get(f"/api/v1/runs/{run_id}", headers=other)).status_code == 404
    assert (await harness.api.get(f"/api/v1/runs/{run_id}/events", headers=other)).status_code == 404
    assert (await harness.api.post(f"/api/v1/runs/{run_id}/cancel", headers=other)).status_code == 404
    assert (await harness.api.get(f"/api/v1/threads/{thread_id}/messages", headers=other)).status_code == 404
    # tenant 2 owns an agent with the same shape but may not continue tenant 1's thread
    agent2 = harness.up.add_agent(tenant_id=2)
    r = await harness.api.post(
        "/api/v1/runs",
        json={"agent_id": agent2["agent_id"], "thread_id": thread_id,
              "input": {"messages": [{"role": "user", "content": "x"}]}},
        headers=other,
    )
    assert r.status_code == 404
    # owner sees it
    r = await harness.api.get(f"/api/v1/runs/{run_id}", headers=harness.headers(1))
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "completed"
    assert body["output"] == "done"
    assert body["totals"] == {"input_tokens": 10, "output_tokens": 5, "tool_calls": 0, "steps": 1}


async def test_idempotency_key_returns_existing_run(harness):
    agent = harness.up.add_agent()
    a = await harness.start_run(agent, idempotency_key="k-1")
    b = await harness.start_run(agent, idempotency_key="k-1")
    assert a["run_id"] == b["run_id"]
    assert a["thread_id"] == b["thread_id"]
    assert await harness.redis.xlen(harness.settings.run_stream) == 1
    other_tenant_agent = harness.up.add_agent(tenant_id=2)
    c = await harness.start_run(other_tenant_agent, tenant_id=2, idempotency_key="k-1")
    assert c["run_id"] != a["run_id"]


async def test_thread_busy(harness):
    agent = harness.up.add_agent()
    first = await harness.start_run(agent)  # stays queued: no worker running
    r = await harness.api.post(
        "/api/v1/runs",
        json={"agent_id": agent["agent_id"], "thread_id": first["thread_id"],
              "input": {"messages": [{"role": "user", "content": "x"}]}},
        headers=harness.headers(),
    )
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == errors.THREAD_BUSY
    await harness.run_to_end(first["run_id"])
    second = await harness.start_run(agent, thread_id=first["thread_id"])
    assert second["thread_id"] == first["thread_id"]


async def test_cancel_running_run_stops_at_next_step(harness):
    up = harness.up
    agent = up.add_agent()
    in_tool = asyncio.Event()
    release = asyncio.Event()

    async def blocking(body):
        in_tool.set()
        await release.wait()
        return {"status": "ok", "content": "x"}

    up.tool_handlers["lookup"] = blocking
    up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})])]
    created = await harness.start_run(agent)
    task = asyncio.create_task(harness.executor.process(uuid.UUID(created["run_id"])))
    await asyncio.wait_for(in_tool.wait(), 5)

    r = await harness.api.post(f"/api/v1/runs/{created['run_id']}/cancel", headers=harness.headers())
    assert r.status_code == 202
    assert r.json()["status"] == "cancelled"
    assert up.revoked == [created["run_id"]]
    release.set()
    await asyncio.wait_for(task, 5)

    row = await harness.store.get_run(uuid.UUID(created["run_id"]))
    assert row.status == "cancelled"
    assert row.tool_calls == 1
    assert len(up.llm_requests) == 1  # no LLM call after the cancel
    events = await harness.events(created["run_id"])
    assert [e.type for e in events].count("run.cancelled") == 1
    # The in-flight tool step finishes after the cancel: its row is recorded, but no
    # event follows the terminal one (streams close at run.cancelled).
    assert events[-1].type == "run.cancelled"
    steps = await harness.store.tool_steps_for_call(uuid.UUID(created["run_id"]), "s1_c1")
    assert [s.status for s in steps] == ["ok"]
    r = await harness.api.post(f"/api/v1/runs/{created['run_id']}/cancel", headers=harness.headers())
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == errors.RUN_NOT_ACTIVE


async def test_cancel_queued_run_never_executes(harness):
    agent = harness.up.add_agent()
    created = await harness.start_run(agent)
    r = await harness.api.post(f"/api/v1/runs/{created['run_id']}/cancel", headers=harness.headers())
    assert r.status_code == 202
    await harness.executor.process(uuid.UUID(created["run_id"]))
    assert harness.up.llm_requests == []
    assert harness.up.minted == []


async def test_sse_replay_with_last_event_id(harness):
    agent = harness.up.add_agent()
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})]), llm_reply("all done")]
    created = await harness.start_run(agent)
    await harness.run_to_end(created["run_id"])
    url = f"/api/v1/runs/{created['run_id']}/events"

    full = parse_sse((await harness.api.get(url, headers=harness.headers())).text)
    assert [int(e["id"]) for e in full] == list(range(1, len(full) + 1))
    assert full[0]["event"] == "run.started"
    assert full[-1]["event"] == "run.completed"

    r = await harness.api.get(url, headers={**harness.headers(), "Last-Event-ID": "3"})
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache, no-transform"
    tail = parse_sse(r.text)
    assert [e["id"] for e in tail] == [e["id"] for e in full[3:]]
    assert [e["event"] for e in tail] == [e["event"] for e in full[3:]]


async def test_post_with_stream_returns_sse_until_terminal(harness):
    agent = harness.up.add_agent()
    harness.up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})]), llm_reply("streamed")]
    await harness.worker.start()
    r = await harness.api.post(
        "/api/v1/runs",
        json={"agent_id": agent["agent_id"], "stream": True, "input": {"messages": [{"role": "user", "content": "x"}]}},
        headers=harness.headers(),
    )
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(r.text)
    names = [e["event"] for e in events]
    assert names[0] == "run.started"
    assert names[-1] == "run.completed"
    assert {"step.llm.completed", "step.tool.started", "step.tool.completed", "message.delta"} <= set(names)
    assert '"output":"streamed"' in events[-1]["data"]


async def test_list_runs_newest_first_with_keyset_pages(harness):
    agent, other_agent = harness.up.add_agent(), harness.up.add_agent()
    created = [await harness.start_run(agent) for _ in range(3)]
    await harness.start_run(other_agent)
    foreign = harness.up.add_agent(tenant_id=2)
    await harness.start_run(foreign, tenant_id=2)
    await harness.run_to_end(created[0]["run_id"])

    url = "/api/v1/runs"
    first = await harness.api.get(url, params={"agent_id": agent["agent_id"], "limit": 2}, headers=harness.headers())
    assert first.status_code == 200, first.text
    page1 = first.json()
    assert [r["run_id"] for r in page1["items"]] == [created[2]["run_id"], created[1]["run_id"]]
    assert page1["next_cursor"]
    second = await harness.api.get(
        url, params={"agent_id": agent["agent_id"], "limit": 2, "cursor": page1["next_cursor"]},
        headers=harness.headers(),
    )
    page2 = second.json()
    assert [r["run_id"] for r in page2["items"]] == [created[0]["run_id"]]
    assert page2["next_cursor"] is None

    done = page2["items"][0]
    assert set(done) == {
        "run_id", "thread_id", "agent_id", "version", "status", "totals", "error_code", "created_at", "ended_at",
    }
    assert done["status"] == "completed"
    assert done["version"] == 1
    assert done["ended_at"]
    assert done["totals"] == {"input_tokens": 10, "output_tokens": 5, "tool_calls": 0, "steps": 1}

    everything = (await harness.api.get(url, headers=harness.headers())).json()["items"]
    assert len(everything) == 4
    assert {r["agent_id"] for r in everything} == {agent["agent_id"], other_agent["agent_id"]}
    theirs = (await harness.api.get(url, headers=harness.headers(2))).json()["items"]
    assert [r["agent_id"] for r in theirs] == [foreign["agent_id"]]


async def test_list_runs_filters_by_thread_and_status(harness):
    agent = harness.up.add_agent()
    a, b = await harness.start_run(agent), await harness.start_run(agent)
    await harness.store.fail_unqueued(uuid.UUID(b["run_id"]), "queue down")

    r = await harness.api.get("/api/v1/runs", params={"thread_id": a["thread_id"]}, headers=harness.headers())
    assert [x["run_id"] for x in r.json()["items"]] == [a["run_id"]]
    r = await harness.api.get("/api/v1/runs", params={"status": "failed"}, headers=harness.headers())
    items = r.json()["items"]
    assert [x["run_id"] for x in items] == [b["run_id"]]
    assert items[0]["error_code"] == "SERVICE_UNAVAILABLE"
    r = await harness.api.get("/api/v1/runs", params={"status": "queued"}, headers=harness.headers())
    assert [x["run_id"] for x in r.json()["items"]] == [a["run_id"]]


async def test_list_runs_rejects_bad_parameters(harness):
    h = harness.headers()
    r = await harness.api.get("/api/v1/runs", params={"cursor": "not-a-cursor"}, headers=h)
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == errors.INVALID_CURSOR
    for params in ({"limit": 0}, {"limit": 101}, {"status": "requires_action"}, {"agent_id": "x"}):
        assert (await harness.api.get("/api/v1/runs", params=params, headers=h)).status_code == 422, params
    assert (await harness.api.get("/api/v1/runs")).status_code == 401


# ── per-caller visibility within a tenant ──

USER_A = {"X-User-ID": str(uuid.UUID(int=101)), "X-API-Key-ID": "", "X-Application-ID": "", "X-Permission-IDS": "[153,156]"}
USER_B = {"X-User-ID": str(uuid.UUID(int=102)), "X-API-Key-ID": "", "X-Application-ID": "", "X-Permission-IDS": "[153,156]"}
TENANT_ADMIN = {"X-User-ID": str(uuid.UUID(int=103)), "X-API-Key-ID": "", "X-Application-ID": "", "X-Permission-IDS": "[5,156]"}
# An API-key request carries the key creator as X-User-ID (here: user A).
KEY_OF_A = {"X-User-ID": USER_A["X-User-ID"], "X-API-Key-ID": "55", "X-Application-ID": "7", "X-Permission-IDS": "[156]"}


async def _run_as(harness, agent, who, **body):
    payload = {"agent_id": agent["agent_id"], "input": {"messages": [{"role": "user", "content": "hi"}]}, **body}
    r = await harness.api.post("/api/v1/runs", json=payload, headers=harness.headers(**who))
    assert r.status_code == 202, r.text
    run = r.json()
    await harness.run_to_end(run["run_id"])
    return run


async def test_users_in_one_tenant_cannot_see_each_others_runs(harness):
    agent = harness.up.add_agent()
    harness.up.llm_script = [llm_reply("a"), llm_reply("b")]
    run_a = await _run_as(harness, agent, USER_A)
    h_b = harness.headers(**USER_B)
    rid, tid = run_a["run_id"], run_a["thread_id"]
    assert (await harness.api.get(f"/api/v1/runs/{rid}", headers=h_b)).status_code == 404
    assert (await harness.api.get(f"/api/v1/runs/{rid}/events", headers=h_b)).status_code == 404
    assert (await harness.api.post(f"/api/v1/runs/{rid}/cancel", headers=h_b)).status_code == 404
    listed = (await harness.api.get("/api/v1/runs", headers=h_b)).json()["items"]
    assert rid not in {r["run_id"] for r in listed}
    cont = await harness.api.post("/api/v1/runs", headers=h_b, json={
        "agent_id": agent["agent_id"], "thread_id": tid, "input": {"messages": [{"role": "user", "content": "x"}]}})
    assert cont.status_code == 404
    # The owner still sees everything.
    assert (await harness.api.get(f"/api/v1/runs/{rid}", headers=harness.headers(**USER_A))).status_code == 200


async def test_tenant_admin_sees_every_run_in_the_tenant(harness):
    agent = harness.up.add_agent()
    harness.up.llm_script = [llm_reply("a")]
    run_a = await _run_as(harness, agent, USER_A)
    h = harness.headers(**TENANT_ADMIN)
    assert (await harness.api.get(f"/api/v1/runs/{run_a['run_id']}", headers=h)).status_code == 200
    assert run_a["run_id"] in {r["run_id"] for r in (await harness.api.get("/api/v1/runs", headers=h)).json()["items"]}


async def test_api_key_runs_are_separate_from_the_key_creators_runs(harness):
    agent = harness.up.add_agent()
    harness.up.llm_script = [llm_reply("a"), llm_reply("b")]
    by_key = await _run_as(harness, agent, KEY_OF_A)
    by_user = await _run_as(harness, agent, USER_A)
    # The key does not see the creator's own runs, and the creator (no key) does not see the key's.
    assert (await harness.api.get(f"/api/v1/runs/{by_user['run_id']}", headers=harness.headers(**KEY_OF_A))).status_code == 404
    assert (await harness.api.get(f"/api/v1/runs/{by_key['run_id']}", headers=harness.headers(**USER_A))).status_code == 404
    assert (await harness.api.get(f"/api/v1/runs/{by_key['run_id']}", headers=harness.headers(**KEY_OF_A))).status_code == 200


async def test_idempotency_key_of_another_caller_conflicts_without_leaking(harness):
    agent = harness.up.add_agent()
    harness.up.llm_script = [llm_reply("a")]
    run_a = await _run_as(harness, agent, USER_A, idempotency_key="shared-key")
    payload = {"agent_id": agent["agent_id"], "idempotency_key": "shared-key", "input": {"messages": [{"role": "user", "content": "x"}]}}
    r = await harness.api.post("/api/v1/runs", json=payload, headers=harness.headers(**USER_B))
    assert r.status_code == 409
    assert "IDEMPOTENCY_KEY_CONFLICT" in r.text
    assert run_a["run_id"] not in r.text


async def test_a_store_error_before_the_run_starts_leaves_it_for_redelivery(harness, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from app.core.errors import TransientError

    agent = harness.up.add_agent()
    created = await harness.start_run(agent)
    run_id = uuid.UUID(created["run_id"])

    async def unavailable(_run_id):
        raise OperationalError("SELECT", {}, ConnectionError("db down"))

    with monkeypatch.context() as m:
        m.setattr(harness.executor.store, "get_run", unavailable)
        with pytest.raises(TransientError):
            await harness.executor.process(run_id)
    assert (await harness.executor.store.get_run(run_id)).status == "queued"


async def test_a_run_needs_a_user_or_an_api_key(harness):
    agent = harness.up.add_agent()
    headers = {k: v for k, v in harness.headers().items() if k not in ("X-User-ID", "X-API-Key-ID")}
    payload = {"agent_id": agent["agent_id"], "input": {"messages": [{"role": "user", "content": "hi"}]}}
    r = await harness.api.post("/api/v1/runs", json=payload, headers=headers)
    assert r.status_code == 401
    r = await harness.api.post(f"/api/v1/a2a/{agent['agent_id']}", json={"jsonrpc": "2.0", "id": 1, "method": "message/send",
                                                                  "params": {}}, headers=headers)
    assert r.status_code == 401


async def test_a2a_and_thread_history_need_an_api_key(harness):
    # The Playground starts runs with the user's login (/runs); everything else is API-only.
    agent = harness.up.add_agent()
    harness.up.llm_script = [llm_reply("a"), llm_reply("b")]
    by_user = await _run_as(harness, agent, USER_A)
    by_key = await _run_as(harness, agent, KEY_OF_A)
    user = harness.headers(**USER_A)
    assert (await harness.api.get(f"/api/v1/threads/{by_user['thread_id']}/messages", headers=user)).status_code == 401
    assert (await harness.api.get(f"/api/v1/a2a/{agent['agent_id']}/.well-known/agent-card.json",
                                  headers=user)).status_code == 401
    r = await harness.api.post(f"/api/v1/a2a/{agent['agent_id']}", json={"jsonrpc": "2.0", "id": 1, "method": "message/send",
                                                                  "params": {}}, headers=user)
    assert r.status_code == 401
    key = harness.headers(**KEY_OF_A)
    assert (await harness.api.get(f"/api/v1/threads/{by_key['thread_id']}/messages", headers=key)).status_code == 200
    # A key reads only its own threads, not the threads of the user who created it.
    assert (await harness.api.get(f"/api/v1/threads/{by_user['thread_id']}/messages", headers=key)).status_code == 404
    assert (await harness.api.get(f"/api/v1/a2a/{agent['agent_id']}/.well-known/agent-card.json",
                                  headers=key)).status_code == 200


async def test_a_permanent_store_error_is_not_retried(harness, monkeypatch):
    from sqlalchemy.exc import DataError

    agent = harness.up.add_agent()
    run_id = uuid.UUID((await harness.start_run(agent))["run_id"])

    async def broken(_run_id):
        raise DataError("SELECT", {}, ValueError("bad value"))

    monkeypatch.setattr(harness.executor.store, "get_run", broken)
    with pytest.raises(DataError):
        await harness.executor.process(run_id)
