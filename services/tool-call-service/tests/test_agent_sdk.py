"""Same scenario as tests/test_agent.py (tool call, then an answer using its
result), but through the openai-agents SDK's Agent/Runner instead of the
hand-rolled loop - proves both paths behave the same way from the outside.
A scripted /chat/completions transport stands in for the model, wired into
AsyncOpenAI's http_client so no real network/LLM call happens.
"""
import json

import httpx
import pytest
from agents import Agent, OpenAIChatCompletionsModel, Runner, function_tool, set_tracing_disabled
from openai import AsyncOpenAI

from app.context import forwarded_headers

set_tracing_disabled(True)


def _mocked_agent(turns: list[dict], tools: list) -> tuple[Agent, list]:
    calls_seen: list = []

    def llm_handler(req: httpx.Request) -> httpx.Response:
        calls_seen.append(json.loads(req.content))
        return httpx.Response(200, json=turns[len(calls_seen) - 1])

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(llm_handler))
    client = AsyncOpenAI(base_url="http://fake/v1", api_key="k", http_client=http_client)
    model = OpenAIChatCompletionsModel(model="fake-model", openai_client=client)
    agent = Agent(name="test-agent", instructions="test", model=model, tools=tools)
    return agent, calls_seen


@pytest.mark.asyncio
async def test_sdk_agent_calls_tool_then_answers():
    turns = [
        {"id": "x", "object": "chat.completion", "created": 0, "model": "m", "choices": [{
            "index": 0, "finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": None,
                "tool_calls": [{
                    "id": "call_1", "type": "function",
                    "function": {"name": "get_tenant_details", "arguments": json.dumps({"tenant_id": "42"})},
                }],
            },
        }]},
        {"id": "y", "object": "chat.completion", "created": 0, "model": "m", "choices": [{
            "index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": "Tenant 42 is Acme, status ACTIVE."},
        }]},
    ]

    async def fake_get_tenant_details(tenant_id: str) -> dict:
        assert tenant_id == "42"
        return {"tenant_id": 42, "organisation": "Acme", "status": "ACTIVE"}

    tool = function_tool(fake_get_tenant_details, name_override="get_tenant_details")
    agent, calls_seen = _mocked_agent(turns, [tool])

    token = forwarded_headers.set({"Authorization": "Bearer t"})
    try:
        result = await Runner.run(agent, "Tell me about tenant 42")
    finally:
        forwarded_headers.reset(token)

    assert result.final_output == "Tenant 42 is Acme, status ACTIVE."
    assert len(calls_seen) == 2
