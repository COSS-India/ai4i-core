"""Proves the loop in app/agent.py without calling a real LLM: a scripted
/chat/completions transport stands in for the model, first asking for the
get_tenant_details tool call, then answering using its result.
"""
import json

import httpx
import pytest

from app import agent as agent_module
from app import tools as tools_module


@pytest.mark.asyncio
async def test_agent_loop_calls_tool_then_answers(monkeypatch):
    turns = [
        {
            "choices": [{"message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": "call_1",
                    "function": {"name": "get_tenant_details", "arguments": json.dumps({"tenant_id": "42"})},
                }],
            }}]
        },
        {
            "choices": [{"message": {
                "role": "assistant",
                "content": "Tenant 42 is Acme, status ACTIVE.",
            }}]
        },
    ]
    calls_seen = []

    def llm_handler(req: httpx.Request) -> httpx.Response:
        calls_seen.append(json.loads(req.content))
        return httpx.Response(200, json=turns[len(calls_seen) - 1])

    real = httpx.AsyncClient
    monkeypatch.setattr(agent_module.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(llm_handler), **kw))

    async def fake_get_tenant_details(tenant_id: str) -> dict:
        assert tenant_id == "42"
        return {"tenant_id": 42, "organisation": "Acme", "status": "ACTIVE"}

    monkeypatch.setitem(tools_module.TOOLS, "get_tenant_details", fake_get_tenant_details)

    reply = await agent_module.run(
        agent_module.DEFAULT_AGENT, "Tell me about tenant 42", headers={"Authorization": "Bearer t"}
    )

    assert reply == "Tenant 42 is Acme, status ACTIVE."
    assert len(calls_seen) == 2
    # second LLM call includes the tool's result as a role="tool" message
    tool_messages = [m for m in calls_seen[1]["messages"] if m.get("role") == "tool"]
    assert len(tool_messages) == 1
    assert json.loads(tool_messages[0]["content"]) == {"tenant_id": 42, "organisation": "Acme", "status": "ACTIVE"}


@pytest.mark.asyncio
async def test_agent_loop_unknown_tool_reports_error_without_crashing(monkeypatch):
    turns = [
        {
            "choices": [{"message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "call_1", "function": {"name": "does_not_exist", "arguments": "{}"}}],
            }}]
        },
        {"choices": [{"message": {"role": "assistant", "content": "I couldn't find that tool."}}]},
    ]
    calls_seen = []

    def llm_handler(req: httpx.Request) -> httpx.Response:
        calls_seen.append(json.loads(req.content))
        return httpx.Response(200, json=turns[len(calls_seen) - 1])

    real = httpx.AsyncClient
    monkeypatch.setattr(agent_module.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(llm_handler), **kw))

    reply = await agent_module.run(agent_module.DEFAULT_AGENT, "call a bogus tool", headers={})

    assert reply == "I couldn't find that tool."
    tool_messages = [m for m in calls_seen[1]["messages"] if m.get("role") == "tool"]
    assert json.loads(tool_messages[0]["content"]) == {"error": "unknown tool: does_not_exist"}
