"""Every HTTP endpoint of both agents, end to end through FastAPI (scripted LLMs).

    LangChain agent                      OpenAI agent
    GET    /api/v1/agent/tools           GET    /api/v1/agent/openai/tools
    POST   /api/v1/agent/tools           POST   /api/v1/agent/openai/tools
    DELETE /api/v1/agent/tools/{id}      DELETE /api/v1/agent/openai/tools/{id}
    POST   /api/v1/agent/chat            POST   /api/v1/agent/openai/chat
"""
import pathlib

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from app.core.config import settings
from app.graph import builder
from app.main import app
from app.openai_agent import loop
from tests.test_openai_agent import ScriptedClient, reply, tool_call

EXAMPLE = pathlib.Path(__file__).parents[1] / "demo/tools/budget_forecast.py"


class ScriptedLLM:
    def __init__(self, replies):
        self.replies = iter(replies)

    async def ainvoke(self, _):
        return next(self.replies)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "dynamic_tools_dir", str(tmp_path / "langchain"))
    monkeypatch.setattr(settings, "openai_dynamic_tools_dir", str(tmp_path / "openai"))
    app.state.graph_version = None  # rebuild the LangGraph graph with the scripted LLM
    with TestClient(app) as c:
        yield c


def upload(client, prefix):
    with EXAMPLE.open("rb") as f:
        return client.post(f"{prefix}/tools", data={"id": "budget_forecast"},
                           files={"file": ("budget_forecast.py", f, "text/x-python")})


@pytest.mark.parametrize("prefix", ["/api/v1/agent", "/api/v1/agent/openai"])
def test_tool_lifecycle(client, prefix):
    before = {t["name"] for t in client.get(f"{prefix}/tools").json()}
    assert {"list_tenants", "execute_python"} <= before

    r = upload(client, prefix)
    assert r.status_code == 201, r.text
    assert r.json()["tools"] == ["budget_forecast_days_until_exhausted", "budget_forecast_format_inr"]

    listed = {t["name"]: t for t in client.get(f"{prefix}/tools").json()}
    assert listed["budget_forecast_format_inr"]["origin"] == "budget_forecast"

    bad = client.post(f"{prefix}/tools", data={"id": "bad"}, files={"file": ("b.py", b"x = 1", "text/x-python")})
    assert bad.status_code == 422

    assert client.delete(f"{prefix}/tools/budget_forecast").status_code == 200
    assert client.delete(f"{prefix}/tools/budget_forecast").status_code == 404
    assert {t["name"] for t in client.get(f"{prefix}/tools").json()} == before


def test_openai_tools_list_shows_openai_definitions(client):
    t = next(t for t in client.get("/api/v1/agent/openai/tools").json() if t["name"] == "get_tenant")
    assert t["definition"]["type"] == "function" and t["definition"]["strict"] is True
    assert t["definition"]["parameters"]["required"] == ["tenant_id"]


def test_uploads_do_not_cross_agents(client):
    upload(client, "/api/v1/agent/openai")
    assert "budget_forecast_format_inr" not in {t["name"] for t in client.get("/api/v1/agent/tools").json()}
    client.delete("/api/v1/agent/openai/tools/budget_forecast")


def test_langchain_chat(client, monkeypatch):
    upload(client, "/api/v1/agent")
    monkeypatch.setattr(builder, "build_llm", lambda: ScriptedLLM([
        AIMessage("", tool_calls=[{"id": "1", "name": "budget_forecast_format_inr", "args": {"amount": 500}}]),
        AIMessage("₹500.00"),
    ]))
    r = client.post("/api/v1/agent/chat", json={"message": "format 500"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["answer"] == "₹500.00"
    assert body["executions"][0]["tool"] == "budget_forecast_format_inr" and body["executions"][0]["status"] == "ok"
    client.delete("/api/v1/agent/tools/budget_forecast")


def test_openai_chat(client, monkeypatch):
    upload(client, "/api/v1/agent/openai")
    llm = ScriptedClient([
        reply(calls=[tool_call("1", "budget_forecast_format_inr", {"amount": 500})]),
        reply("₹500.00"),
    ])
    monkeypatch.setattr(loop, "make_client", lambda: llm)
    r = client.post("/api/v1/agent/openai/chat", json={"message": "format 500"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["answer"] == "₹500.00"
    assert body["executions"][0]["tool"] == "budget_forecast_format_inr" and body["executions"][0]["status"] == "ok"
    assert llm.requests[1]["messages"][-1]["content"] == "₹500.00"
    client.delete("/api/v1/agent/openai/tools/budget_forecast")
