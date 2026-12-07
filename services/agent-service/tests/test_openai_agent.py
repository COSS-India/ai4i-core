"""OpenAI agent: OpenAI-spec tools, uploaded tools, and the chat-completions loop.

No real LLM: a scripted client returns the chat-completions replies in order
and records what it was sent.
"""
import json
import pathlib
from types import SimpleNamespace as NS

import pytest

from app.core.config import settings
from app.openai_agent import loop, tools
from app.tools.dynamic import openai_tools
from app.tools.dynamic.parser import ScriptError

EXAMPLE = (pathlib.Path(__file__).parents[1] / "demo/tools/budget_forecast.py").read_text()


@pytest.fixture(autouse=True)
def tools_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "openai_dynamic_tools_dir", str(tmp_path))
    yield
    for tid in ("budget_forecast", "bad", "get"):
        openai_tools.uninstall(tid)


def tool_call(id_, name, args):
    return NS(id=id_, type="function", function=NS(name=name, arguments=json.dumps(args)))


def reply(content=None, calls=None):
    return NS(choices=[NS(message=NS(content=content, tool_calls=calls))])


class ScriptedClient:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.requests = []
        self.chat = NS(completions=NS(create=self._create))

    async def _create(self, **kwargs):
        self.requests.append(json.loads(json.dumps(kwargs, default=str)))
        return next(self.replies)


def script(monkeypatch, replies) -> ScriptedClient:
    client = ScriptedClient(replies)
    monkeypatch.setattr(loop, "make_client", lambda: client)
    return client


# ── definitions ──

def test_uploaded_tool_becomes_strict_openai_function():
    assert openai_tools.install("budget_forecast", EXAMPLE) == [
        "budget_forecast_days_until_exhausted", "budget_forecast_format_inr"]
    d = next(d for d in tools.definitions() if d["name"] == "budget_forecast_format_inr")
    assert d["type"] == "function" and d["strict"] is True
    assert d["parameters"] == {"type": "object", "properties": {"amount": {"type": "number"}},
                               "required": ["amount"], "additionalProperties": False}
    assert tools.origin("budget_forecast_format_inr") == "budget_forecast"
    assert tools.origin("list_tenants") == "builtin"


def test_optional_args_are_nullable_and_untyped_args_turn_strict_off():
    openai_tools.install("bad", "from typing import Literal\nclass Tools:\n"
                                "    def a(self, n: int, mode: Literal['x', 'y'] = 'x') -> str:\n        'doc'\n        return mode\n"
                                "    def b(self, payload: dict) -> dict:\n        'doc'\n        return payload\n")
    a = next(d for d in tools.definitions() if d["name"] == "bad_a")
    assert a["parameters"]["required"] == ["n", "mode"]
    assert a["parameters"]["properties"]["mode"]["type"] == ["string", "null"]
    assert a["parameters"]["properties"]["mode"]["enum"] == ["x", "y", None]
    b = next(d for d in tools.definitions() if d["name"] == "bad_b")
    assert b["strict"] is False


def test_chat_completions_shape_wraps_definitions():
    wrapped = {t["function"]["name"]: t for t in tools.chat_completions_tools()}
    assert set(wrapped) >= {"list_tenants", "get_tenant", "execute_python"}
    assert wrapped["get_tenant"]["type"] == "function" and "type" not in wrapped["get_tenant"]["function"]


def test_upload_cannot_shadow_builtin():
    with pytest.raises(ScriptError, match="built-in"):
        openai_tools.install("get", "class Tools:\n    def tenant(self) -> str:\n        'doc'\n        return ''\n")


def test_openai_and_langchain_uploads_are_separate(tmp_path, monkeypatch):
    from app.tools import registry
    monkeypatch.setattr(settings, "dynamic_tools_dir", str(tmp_path / "lc"))
    openai_tools.install("budget_forecast", EXAMPLE)
    assert not any(n.startswith("budget_forecast_") for n in registry.names())


def test_load_all_restores_from_store():
    openai_tools.install("budget_forecast", EXAMPLE)
    openai_tools._remove("budget_forecast")  # simulate a restart
    assert "budget_forecast" in openai_tools.load_all()
    assert "budget_forecast_format_inr" in openai_tools.names()


# ── loop ──

@pytest.mark.asyncio
async def test_loop_runs_uploaded_tool_then_answers(monkeypatch):
    openai_tools.install("budget_forecast", EXAMPLE)
    client = script(monkeypatch, [
        reply(calls=[tool_call("c1", "budget_forecast_format_inr", {"amount": 1234567})]),
        reply("₹12,34,567.00"),
    ])
    out = await loop.run("format 1234567")
    assert out["answer"] == "₹12,34,567.00"
    assert out["decisions"][0]["tool_calls"] == [{"tool": "budget_forecast_format_inr", "args": {"amount": 1234567}}]
    assert out["executions"][0]["status"] == "ok"
    # second request carries the assistant tool call and its result
    msgs = client.requests[1]["messages"]
    assert msgs[-2]["tool_calls"][0]["id"] == "c1"
    assert msgs[-1] == {"role": "tool", "tool_call_id": "c1", "content": "₹12,34,567.00"}
    assert any(t["function"]["name"] == "budget_forecast_format_inr" for t in client.requests[0]["tools"])


@pytest.mark.asyncio
async def test_same_turn_calls_overlap(monkeypatch):
    slow = "import time; time.sleep(1); print({})"
    script(monkeypatch, [
        reply(calls=[tool_call("a", "execute_python", {"code": slow.format(1)}),
                     tool_call("b", "execute_python", {"code": slow.format(2)})]),
        reply("done"),
    ])
    a, b = (await loop.run("go"))["executions"]
    assert a["start_ms"] < b["end_ms"] and b["start_ms"] < a["end_ms"]


@pytest.mark.asyncio
async def test_tool_error_goes_back_to_llm(monkeypatch):
    openai_tools.install("bad", "class Tools:\n    def boom(self) -> str:\n        'doc'\n        raise KeyError('nope')\n")
    client = script(monkeypatch, [reply(calls=[tool_call("1", "bad_boom", {})]), reply("It failed.")])
    out = await loop.run("go")
    assert out["answer"] == "It failed." and out["executions"][0]["status"] == "error"
    assert "KeyError" in client.requests[1]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_max_steps_forces_an_answer_without_tools(monkeypatch):
    monkeypatch.setattr(settings, "agent_max_steps", 1)
    client = script(monkeypatch, [
        reply(calls=[tool_call("1", "execute_python", {"code": "print(1)"})]),
        reply("stopped"),
    ])
    assert (await loop.run("go"))["answer"] == "stopped"
    assert "tools" in client.requests[0] and "tools" not in client.requests[1]
