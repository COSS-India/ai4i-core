"""DB-backed worker-crash tests (design §6.3): resume from checkpoint, write tools not repeated."""

import asyncio
import uuid
from datetime import timedelta

from sqlalchemy import update

from app.core import errors
from app.models import runs
from app.runtime.executor import heartbeat_key
from tests.conftest import llm_reply, orig, tool_call


class WorkerKilled(BaseException):
    """Stands in for the process dying mid-call: no except-Exception handler sees it."""


async def crash(run_id: uuid.UUID, harness) -> None:
    try:
        await harness.executor.process(run_id)
    except WorkerKilled:
        return
    raise AssertionError("worker was expected to die")


def tool_messages(request) -> dict:
    return {orig(m["tool_call_id"]): m["content"] for m in request["body"]["messages"] if m["role"] == "tool"}


async def test_started_write_tool_is_not_repeated_after_crash(harness):
    up = harness.up
    agent = up.add_agent()
    calls = {"create_ticket": 0, "lookup": 0}

    async def create_ticket(body):
        calls["create_ticket"] += 1
        # Die only once lookup's result is saved, whatever the machine's speed.
        run = uuid.UUID(body["run_id"])
        for _ in range(500):
            if ("lookup", "ok") in [(s.exposed_name, s.status) for s in await harness.steps(run)]:
                break
            await asyncio.sleep(0.01)
        raise WorkerKilled()

    def lookup(body):
        calls["lookup"] += 1
        return {"status": "ok", "content": "lookup result"}

    up.tool_handlers.update(create_ticket=create_ticket, lookup=lookup)
    up.llm_script = [
        llm_reply("", [tool_call("c1", "lookup", {"q": "x"}), tool_call("c2", "create_ticket", {"title": "t"})]),
        llm_reply("resumed and finished"),
    ]
    created = await harness.start_run(agent)
    run_id = uuid.UUID(created["run_id"])
    await crash(run_id, harness)

    row = await harness.store.get_run(run_id)
    assert row.status == "running"
    assert [(s.exposed_name, s.status) for s in await harness.steps(run_id) if s.type == "tool"] == [
        ("lookup", "ok"), ("create_ticket", "started")]

    row = await harness.run_to_end(run_id)
    assert row.status == "completed"
    assert row.output == "resumed and finished"
    assert calls == {"create_ticket": 1, "lookup": 1}
    assert len(up.minted) == 2  # a fresh run token for the resumed attempt
    results = tool_messages(up.llm_requests[-1])
    assert results["c1"] == "lookup result"  # saved write from before the crash
    assert results["c2"].startswith(f"ERROR {errors.TOOL_RESULT_UNKNOWN}")
    tool_steps = [(s.exposed_name, s.status, s.error_code) for s in await harness.steps(run_id) if s.type == "tool"]
    assert tool_steps == [("lookup", "ok", None), ("create_ticket", "unknown", errors.TOOL_RESULT_UNKNOWN)]
    events = [e.type for e in await harness.events(run_id)]
    assert events.count("run.started") == 1
    assert events[-1] == "run.completed"
    assert row.tool_calls == 2
    assert row.steps == 2


async def test_started_read_tool_is_retried_once(harness):
    up = harness.up
    agent = up.add_agent()
    attempts = []

    def lookup(body):
        attempts.append(orig(body["tool_call_id"]))
        if len(attempts) <= 2:
            raise WorkerKilled()
        return {"status": "ok", "content": "never reached"}

    up.tool_handlers["lookup"] = lookup
    up.llm_script = [llm_reply("", [tool_call("c1", "lookup", {"q": "x"})]), llm_reply("ok")]
    run_id = uuid.UUID((await harness.start_run(agent))["run_id"])

    await crash(run_id, harness)          # attempt 1 dies
    await crash(run_id, harness)          # resume: read tool retried once, dies again
    row = await harness.run_to_end(run_id)  # no third attempt: result unknown
    assert attempts == ["c1", "c1"]
    assert row.status == "completed"
    assert tool_messages(up.llm_requests[-1])["c1"].startswith(f"ERROR {errors.TOOL_RESULT_UNKNOWN}")
    statuses = [s.status for s in await harness.steps(run_id) if s.type == "tool"]
    assert statuses == ["abandoned", "unknown"]


async def test_crash_during_llm_call_reruns_the_llm_step(harness):
    up = harness.up
    agent = up.add_agent()
    state = {"n": 0}
    real_chat = harness.executor.clients.chat

    async def flaky_chat(token, payload, context):
        state["n"] += 1
        if state["n"] == 1:
            raise WorkerKilled()
        return await real_chat(token, payload, context)

    harness.executor.clients.chat = flaky_chat
    up.llm_script = [llm_reply("after resume")]
    run_id = uuid.UUID((await harness.start_run(agent))["run_id"])
    await crash(run_id, harness)
    row = await harness.run_to_end(run_id)
    assert row.status == "completed"
    assert row.output == "after resume"
    assert [(s.type, s.status) for s in await harness.steps(run_id)] == [("llm", "abandoned"), ("llm", "ok")]
    assert [m["role"] for m in up.llm_requests[-1]["body"]["messages"]] == ["system", "user"]


async def test_live_lease_blocks_second_worker(harness):
    agent = harness.up.add_agent()
    run_id = uuid.UUID((await harness.start_run(agent))["run_id"])
    await harness.redis.set(heartbeat_key(run_id), "other-worker", px=60_000)
    await harness.executor.process(run_id)
    assert harness.up.llm_requests == []
    assert (await harness.store.get_run(run_id)).status == "queued"
    await harness.redis.delete(heartbeat_key(run_id))


async def test_reaper_reclaims_entry_of_dead_consumer(harness):
    up = harness.up
    agent = up.add_agent()
    up.llm_script = [llm_reply("", [tool_call("c1", "create_ticket", {"title": "t"})]), llm_reply("reaped")]

    async def create_ticket(body):
        raise WorkerKilled()

    up.tool_handlers["create_ticket"] = create_ticket
    run_id = uuid.UUID((await harness.start_run(agent))["run_id"])
    # A consumer that reads the entry and dies mid-run, leaving it pending.
    stream, group = harness.settings.run_stream, harness.settings.run_consumer_group
    entries = await harness.redis.xreadgroup(group, "dead-consumer", {stream: ">"}, count=1)
    assert entries[0][1][0][1]["run_id"] == str(run_id)
    await crash(run_id, harness)

    worker = harness.worker
    worker.settings = harness.settings.model_copy(update={"heartbeat_stale_s": 0.3})
    await worker.reap_once()
    assert not worker.inflight  # not idle long enough yet
    await asyncio.sleep(0.4)
    await worker.reap_once()
    while worker.inflight:  # the reclaimed run finishes
        await asyncio.gather(*list(worker.inflight), return_exceptions=True)

    row = await harness.store.get_run(run_id)
    assert row.status == "completed"
    assert row.output == "reaped"
    assert await harness.redis.xlen(stream) == 0
    assert tool_messages(up.llm_requests[-1])["c1"].startswith(f"ERROR {errors.TOOL_RESULT_UNKNOWN}")


async def test_reaper_requeues_running_run_with_stale_heartbeat(harness):
    agent = harness.up.add_agent()
    run_id = uuid.UUID((await harness.start_run(agent))["run_id"])
    stream, group = harness.settings.run_stream, harness.settings.run_consumer_group
    await harness.redis.xreadgroup(group, "dead-consumer", {stream: ">"}, count=1)
    await harness.redis.xtrim(stream, maxlen=0)  # the stream lost the entry
    async with harness.engine.begin() as conn:
        await conn.execute(update(runs).where(runs.c.id == run_id).values(
            status="running", heartbeat_at=runs.c.created_at - timedelta(minutes=5)))

    await harness.worker.reap_once()
    assert await harness.redis.xlen(stream) == 1
    await harness.worker.reap_once()  # heartbeat_at was bumped: not re-enqueued twice
    assert await harness.redis.xlen(stream) == 1


async def test_a_stream_entry_without_a_run_id_is_dropped_and_the_worker_goes_on(harness):
    agent = harness.up.add_agent()
    stream = harness.settings.run_stream
    await harness.redis.xadd(stream, {"junk": "x"})
    await harness.redis.xadd(stream, {"run_id": "not-a-uuid"})
    run_id = uuid.UUID((await harness.start_run(agent))["run_id"])

    await harness.worker.start()
    row = await harness.wait_terminal(run_id)
    assert row.status == "completed"
    for _ in range(100):
        if await harness.redis.xlen(stream) == 0:
            break
        await asyncio.sleep(0.05)
    assert await harness.redis.xlen(stream) == 0


async def test_reaper_expires_a_queued_run_past_its_wall_clock_that_no_worker_received(harness):
    agent = harness.up.add_agent()
    lost = uuid.UUID((await harness.start_run(agent))["run_id"])
    recent = uuid.UUID((await harness.start_run(agent))["run_id"])
    await harness.redis.xtrim(harness.settings.run_stream, maxlen=0)  # the stream lost both entries
    async with harness.engine.begin() as conn:
        await conn.execute(update(runs).where(runs.c.id == lost).values(
            created_at=runs.c.created_at - timedelta(hours=1)))

    await harness.worker.reap_once()
    row = await harness.store.get_run(lost)
    assert row.status == "expired"
    assert row.error["code"] == errors.RUN_EXPIRED
    assert (await harness.events(lost))[-1].type == "run.failed"
    assert (await harness.store.get_run(recent)).status == "queued"


async def test_a_finished_run_revokes_its_token(harness):
    agent = harness.up.add_agent()
    harness.up.llm_script = [llm_reply("done")]
    run_id = uuid.UUID((await harness.start_run(agent))["run_id"])
    assert (await harness.run_to_end(run_id)).status == "completed"
    assert harness.up.revoked == [str(run_id)]


async def test_a_failed_token_revoke_does_not_change_the_run(harness, monkeypatch):
    from unittest.mock import AsyncMock

    agent = harness.up.add_agent()
    harness.up.llm_script = [llm_reply("done")]
    revoke = AsyncMock(side_effect=RuntimeError("auth down"))
    monkeypatch.setattr(harness.executor.clients, "revoke_run", revoke)
    run_id = uuid.UUID((await harness.start_run(agent))["run_id"])
    assert (await harness.run_to_end(run_id)).status == "completed"
    revoke.assert_awaited_once_with(str(run_id))
