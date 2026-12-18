"""A2A endpoints: agent card, JSON-RPC 0.3 (LiteLLM's wire format) and 1.0 (the a2a-sdk client)."""

import asyncio
import json
import uuid

import httpx
import pytest
from a2a.client import ClientConfig, create_client
from a2a.types import GetTaskRequest, ListTasksRequest, Message, Part, Role, SendMessageRequest, TaskState

from tests.conftest import llm_reply, tool_call

ANSWER = "The answer is 42."


def a2a_http(harness, tenant_id: int = 1, **headers) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=harness.api._transport,
        base_url="http://runtime.test",
        headers={**harness.headers(tenant_id), **headers},
        timeout=30,
    )


def agent_base(agent: dict) -> str:
    return f"http://runtime.test/api/v1/a2a/{agent['agent_id']}"


def rpc(method: str, params: dict) -> dict:
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}


def message_03(text: str, **extra) -> dict:
    """A user message as LiteLLM's chat bridge sends it (A2A 0.3)."""
    return {"kind": "message", "role": "user", "messageId": str(uuid.uuid4()),
            "parts": [{"kind": "text", "text": text}], **extra}


def litellm_text(chunk: dict) -> str:
    """The text LiteLLM's A2A bridge takes from a response or stream chunk (same lookup order)."""
    result = chunk.get("result") or {}
    parts_of = lambda m: " ".join(p.get("text", "") for p in m.get("parts", []) if "text" in p)  # noqa: E731
    if "parts" in result:
        return parts_of(result)
    if result.get("message"):
        return parts_of(result["message"])
    if isinstance(result.get("artifact"), dict):
        return parts_of(result["artifact"])
    if (result.get("status") or {}).get("message"):
        return parts_of(result["status"]["message"])
    if result.get("artifacts"):
        return parts_of(result["artifacts"][0])
    return ""


def script_tool_then_answer(harness) -> None:
    harness.up.llm_script = [llm_reply(calls=[tool_call("c1", "lookup", {"q": "x"})]), llm_reply(ANSWER)]


# ── agent card ───────────────────────────────────────────────────────────────


async def test_agent_card(harness):
    agent = harness.up.add_agent()
    async with a2a_http(harness) as http:
        r = await http.get(f"{agent_base(agent)}/.well-known/agent-card.json")
    assert r.status_code == 200, r.text
    card = r.json()
    assert card["name"] == agent["name"]
    assert card["version"] == "1"
    assert card["url"] == agent_base(agent)  # A2A 0.3 field
    assert {(i["url"], i["protocolVersion"]) for i in card["supportedInterfaces"]} == {
        (agent_base(agent), "1.0"), (agent_base(agent), "0.3")}
    assert card["capabilities"]["streaming"] is True
    assert [s["id"] for s in card["skills"]] == ["lookup", "create_ticket"]
    assert card["securitySchemes"]["bearer"]["httpAuthSecurityScheme"]["scheme"] == "bearer"
    assert "You are a test agent" not in r.text  # instructions stay private


async def test_agent_card_uses_forwarded_origin(harness):
    agent = harness.up.add_agent()
    async with a2a_http(harness, **{"X-Forwarded-Proto": "https", "X-Forwarded-Host": "gw.example"}) as http:
        card = (await http.get(f"{agent_base(agent)}/.well-known/agent-card.json")).json()
    assert card["url"] == f"https://gw.example/api/v1/a2a/{agent['agent_id']}"


async def test_foreign_or_unknown_agent_is_404_and_identity_required(harness):
    foreign = harness.up.add_agent(tenant_id=2)
    async with a2a_http(harness) as http:
        assert (await http.get(f"{agent_base(foreign)}/.well-known/agent-card.json")).status_code == 404
        r = await http.post(agent_base(foreign), json=rpc("message/send", {"message": message_03("x")}))
        assert r.status_code == 404
    r = await harness.api.get(f"{agent_base(foreign)}/.well-known/agent-card.json")
    assert r.status_code == 401


# ── A2A 0.3: what LiteLLM sends ─────────────────────────────────────────────


async def test_v03_send_blocking_then_follow_up_in_same_context(harness):
    agent = harness.up.add_agent()
    await harness.worker.start()
    script_tool_then_answer(harness)
    async with a2a_http(harness) as http:
        r = await http.post(agent_base(agent), json=rpc(
            "message/send", {"message": message_03("what?"), "configuration": {"blocking": True}}))
        body = r.json()
        assert "error" not in body, body
        task = body["result"]
        assert task["kind"] == "task"
        assert task["status"]["state"] == "completed"
        assert task["artifacts"][0]["parts"][0]["text"] == ANSWER
        assert "message" not in task["status"]
        assert litellm_text(body) == ANSWER
        assert task["metadata"]["tool_calls"] == 1

        row = await harness.store.get_run(uuid.UUID(task["id"]))
        assert str(row.thread_id) == task["contextId"]
        assert (row.application_id, row.api_key_id) == (7, 12)  # billed to the calling key's application

        harness.up.llm_script = [llm_reply("Still 42.")]
        r = await http.post(agent_base(agent), json=rpc(
            "message/send", {"message": message_03("sure?", contextId=task["contextId"])}))
        follow_up = r.json()["result"]
        assert follow_up["contextId"] == task["contextId"]
        assert follow_up["id"] != task["id"]
        assert follow_up["artifacts"][0]["parts"][0]["text"] == "Still 42."


@pytest.mark.parametrize("context_id", [str(uuid.uuid4()), "trace-not-a-uuid"])
async def test_v03_client_generated_context_starts_then_continues_a_thread(harness, context_id):
    """LiteLLM puts its trace id in contextId, also on the first message."""
    agent = harness.up.add_agent()
    await harness.worker.start()
    async with a2a_http(harness) as http:
        async def send(text):
            harness.up.llm_script = [llm_reply(f"re: {text}")]
            body = (await http.post(agent_base(agent), json=rpc(
                "message/send", {"message": message_03(text, contextId=context_id)}))).json()
            assert "error" not in body, body
            return body

        first, second = await send("one"), await send("two")
    assert litellm_text(first) == "re: one"
    assert litellm_text(second) == "re: two"
    assert first["result"]["contextId"] == second["result"]["contextId"]
    if context_id != "trace-not-a-uuid":
        assert first["result"]["contextId"] == context_id
    contents = [m["content"] for m in harness.up.llm_requests[-1]["body"]["messages"]]
    assert contents[-3:] == ["one", "re: one", "two"]  # the thread's history reached the model


async def test_v03_context_in_use_elsewhere_is_rejected(harness):
    agent, other_agent = harness.up.add_agent(), harness.up.add_agent()
    foreign_agent = harness.up.add_agent(tenant_id=2)
    context_id = str(uuid.uuid4())

    async def send(http, to):
        return (await http.post(agent_base(to), json=rpc("message/send", {
            "message": message_03("x", contextId=context_id), "configuration": {"blocking": False}}))).json()

    async with a2a_http(harness) as http:
        assert (await send(http, agent))["result"]["contextId"] == context_id
        error = (await send(http, other_agent))["error"]
        assert error["code"] == -32602
        assert error["data"]["code"] == "THREAD_AGENT_MISMATCH"
    async with a2a_http(harness, tenant_id=2) as http:
        error = (await send(http, foreign_agent))["error"]
        assert error["code"] == -32602
        assert error["data"]["code"] == "NOT_FOUND"
    async with a2a_http(harness, **{"X-API-Key-ID": "99"}) as http:  # same tenant, another key
        error = (await send(http, agent))["error"]
        assert error["code"] == -32602
        assert error["data"]["code"] == "NOT_FOUND"


async def test_v03_concurrent_first_messages_share_one_thread(harness):
    agent = harness.up.add_agent()  # worker not started: the first run stays queued
    context_id = str(uuid.uuid4())
    async with a2a_http(harness) as http:
        bodies = [r.json() for r in await asyncio.gather(*(
            http.post(agent_base(agent), json=rpc("message/send", {
                "message": message_03("x", contextId=context_id), "configuration": {"blocking": False}}))
            for _ in range(2)))]
    assert sum("result" in b for b in bodies) == 1
    assert [b["error"]["data"]["code"] for b in bodies if "error" in b] == ["THREAD_BUSY"]


async def test_v03_stream_gives_litellm_only_the_answer(harness):
    agent = harness.up.add_agent()
    await harness.worker.start()
    script_tool_then_answer(harness)
    async with a2a_http(harness) as http:
        # LiteLLM puts "stream": true beside the JSON-RPC members of its stream request.
        r = await http.post(agent_base(agent), json={**rpc("message/stream", {"message": message_03("what?")}), "stream": True})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    chunks = [json.loads(line[len("data: "):]) for line in r.text.splitlines() if line.startswith("data: ")]
    kinds = [c["result"]["kind"] for c in chunks]
    assert kinds[0] == "task"
    assert kinds[-1] == "status-update"
    assert chunks[-1]["result"]["status"]["state"] == "completed"
    tool_updates = [c["result"]["metadata"] for c in chunks if (c["result"].get("metadata") or {}).get("tool")]
    assert {u["event"] for u in tool_updates} == {"step.tool.started", "step.tool.completed"}
    assert "".join(litellm_text(c) for c in chunks) == ANSWER


async def test_v03_return_immediately_then_cancel(harness):
    agent = harness.up.add_agent()  # worker not started: the run stays queued
    async with a2a_http(harness) as http:
        r = await http.post(agent_base(agent), json=rpc(
            "message/send", {"message": message_03("x"), "configuration": {"blocking": False}}))
        task = r.json()["result"]
        assert task["status"]["state"] == "submitted"
        r = await http.post(agent_base(agent), json=rpc("tasks/cancel", {"id": task["id"]}))
        assert r.json()["result"]["status"]["state"] == "canceled"
        assert task["id"] in harness.up.revoked
        r = await http.post(agent_base(agent), json=rpc("tasks/cancel", {"id": task["id"]}))
        assert "not cancelable" in r.json()["error"]["message"].lower() or r.json()["error"]["code"] == -32002


async def test_v03_rejected_inputs(harness):
    agent = harness.up.add_agent()
    other = harness.up.add_agent()
    async with a2a_http(harness) as http:
        async def error(method, params):
            body = (await http.post(agent_base(agent), json=rpc(method, params))).json()
            assert "error" in body, body
            return body["error"]

        assert (await error("message/send", {"message": message_03("x", taskId=str(uuid.uuid4()))}))["code"] == -32004
        file_msg = {**message_03("x"), "parts": [{"kind": "file", "file": {"uri": "https://x/y.pdf"}}]}
        assert (await error("message/send", {"message": file_msg}))["code"] == -32005
        assert (await error("tasks/get", {"id": str(uuid.uuid4())}))["code"] == -32001

        # a task of another agent is not visible through this agent's endpoint
        r = await http.post(agent_base(other), json=rpc(
            "message/send", {"message": message_03("x"), "configuration": {"blocking": False}}))
        assert (await error("tasks/get", {"id": r.json()["result"]["id"]}))["code"] == -32001


async def test_suspended_agent_rejects_messages(harness):
    agent = harness.up.add_agent(status="suspended")
    async with a2a_http(harness) as http:
        body = (await http.post(agent_base(agent), json=rpc("message/send", {"message": message_03("x")}))).json()
    assert body["error"]["code"] == -32602
    assert body["error"]["data"]["code"] == "AGENT_SUSPENDED"


# ── A2A 1.0: the official a2a-sdk client ────────────────────────────────────


def _request(text: str) -> SendMessageRequest:
    return SendMessageRequest(
        message=Message(message_id=str(uuid.uuid4()), role=Role.ROLE_USER, parts=[Part(text=text)]))


async def test_v10_sdk_client_stream_get_and_list(harness):
    agent = harness.up.add_agent()
    await harness.worker.start()
    script_tool_then_answer(harness)
    async with a2a_http(harness) as http:
        client = await create_client(
            agent_base(agent),
            ClientConfig(httpx_client=http, streaming=True),
            resolver_http_kwargs={"headers": harness.headers()},
        )
        events = [e async for e in client.send_message(_request("what?"))]
        assert events[0].HasField("task")
        artifacts = [e.artifact_update.artifact for e in events if e.HasField("artifact_update")]
        assert [p.text for a in artifacts for p in a.parts] == [ANSWER]
        assert events[-1].status_update.status.state == TaskState.TASK_STATE_COMPLETED
        task_id = events[0].task.id

        task = await client.get_task(GetTaskRequest(id=task_id))
        assert task.status.state == TaskState.TASK_STATE_COMPLETED
        assert task.artifacts[0].parts[0].text == ANSWER

        listed = await client.list_tasks(ListTasksRequest(include_artifacts=True))
        assert [t.id for t in listed.tasks] == [task_id]
        assert listed.tasks[0].artifacts[0].parts[0].text == ANSWER


async def test_v10_sdk_client_blocking(harness):
    agent = harness.up.add_agent()
    await harness.worker.start()
    harness.up.llm_script = [llm_reply(ANSWER)]
    async with a2a_http(harness) as http:
        client = await create_client(
            agent_base(agent),
            ClientConfig(httpx_client=http, streaming=False),
            resolver_http_kwargs={"headers": harness.headers()},
        )
        events = [e async for e in client.send_message(_request("what?"))]
    assert len(events) == 1
    assert events[0].task.status.state == TaskState.TASK_STATE_COMPLETED
    assert events[0].task.artifacts[0].parts[0].text == ANSWER
