import pathlib

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from app.core.config import settings
from app.graph import builder
from app.graph.trace import ToolTraceHandler
from app.tools import registry
from app.tools.dynamic import manager
from app.tools.dynamic.parser import ScriptError, parse_tools

EXAMPLE = (pathlib.Path(__file__).parents[1] / "demo/tools/budget_forecast.py").read_text()


@pytest.fixture(autouse=True)
def tools_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "dynamic_tools_dir", str(tmp_path))
    yield
    for tid in ("budget_forecast", "bad"):
        manager.uninstall(tid)


def tool(name):
    return next(t for t in registry.all() if t.name == name)


def test_schema_from_ast():
    specs = {s.method: s for s in parse_tools(EXAMPLE)}
    p = specs["days_until_exhausted"].parameters
    assert p["required"] == ["budget_total", "budget_used", "days_elapsed"]
    assert p["properties"]["days_elapsed"] == {"type": "integer"}


def test_parsing_never_runs_the_script(tmp_path):
    marker = tmp_path / "ran"
    src = f"open({str(marker)!r}, 'w')\nclass Tools:\n    def f(self) -> str:\n        'doc'\n        return 'x'\n"
    parse_tools(src)
    assert not marker.exists()


@pytest.mark.parametrize("src,err", [
    ("def f(): pass", "class Tools"),
    ("class Tools:\n    def f(self, x: int):\n        return x\n", "docstring"),
    ("class Tools(:", "syntax"),
])
def test_bad_scripts_rejected(src, err):
    with pytest.raises(ScriptError, match=err):
        parse_tools(src)


@pytest.mark.asyncio
async def test_upload_then_call_runs_in_process():
    v = registry.version
    names = manager.install("budget_forecast", EXAMPLE)
    assert set(names) == {"budget_forecast_days_until_exhausted", "budget_forecast_format_inr"}
    assert registry.version > v

    out = await tool("budget_forecast_format_inr").ainvoke({"amount": 1234567})
    assert out == "₹12,34,567.00"
    out = await tool("budget_forecast_days_until_exhausted").ainvoke(
        {"budget_total": 1000, "budget_used": 100, "days_elapsed": 10})
    assert out["days_left"] == 90.0

    # what bind_tools sends to the LLM
    fn = convert_to_openai_tool(tool("budget_forecast_format_inr"))["function"]
    assert fn["parameters"]["properties"]["amount"]["type"] == "number"


@pytest.mark.asyncio
async def test_runtime_error_goes_back_to_llm_as_text(monkeypatch):
    manager.install("bad", "class Tools:\n    def boom(self) -> str:\n        'doc'\n        raise KeyError('nope')\n")
    monkeypatch.setattr(builder, "build_llm", lambda: _Scripted([
        AIMessage("", tool_calls=[{"id": "1", "name": "bad_boom", "args": {}}]),
        AIMessage("It failed."),
    ]))
    tracer = ToolTraceHandler()
    result = await builder.build_graph().ainvoke({"messages": [HumanMessage("go")]},
                                                 config={"callbacks": [tracer]})
    tool_msg = result["messages"][2]
    assert tool_msg.status == "error" and "KeyError" in tool_msg.content  # ToolNode caught it
    assert tracer.executions()[0]["status"] == "error"                   # callback recorded it


def test_script_that_fails_to_load_is_rejected_and_not_saved(tmp_path):
    with pytest.raises(ScriptError, match="failed to load"):
        manager.install("bad", "import not_a_real_module\nclass Tools:\n    def f(self) -> str:\n        'doc'\n")
    assert not (tmp_path / "bad.py").exists()
    assert not any(n.startswith("bad_") for n in registry.names())


@pytest.mark.asyncio
async def test_sync_method_runs_off_the_event_loop():
    manager.install("bad", "import threading\nclass Tools:\n    def where(self) -> str:\n"
                           "        'doc'\n        return threading.current_thread().name\n")
    assert await tool("bad_where").ainvoke({}) != "MainThread"


def test_delete_unregisters():
    manager.install("budget_forecast", EXAMPLE)
    manager.uninstall("budget_forecast")
    assert not any(n.startswith("budget_forecast_") for n in registry.names())


def test_load_all_restores_from_store():
    manager.install("budget_forecast", EXAMPLE)
    registry.remove_dynamic("budget_forecast")  # simulate a restart
    assert "budget_forecast" in manager.load_all()
    assert "budget_forecast_format_inr" in registry.names()


@pytest.mark.asyncio
async def test_uploaded_tool_usable_by_graph_without_restart(monkeypatch):
    manager.install("budget_forecast", EXAMPLE)
    monkeypatch.setattr(builder, "build_llm", lambda: _Scripted([
        AIMessage("", tool_calls=[{"id": "1", "name": "budget_forecast_format_inr", "args": {"amount": 500}}]),
        AIMessage("₹500.00"),
    ]))
    result = await builder.build_graph().ainvoke({"messages": [HumanMessage("format 500")]})
    assert result["messages"][2].content == "₹500.00"  # ToolMessage from the uploaded method


class _Scripted:
    def __init__(self, replies):
        self.replies = iter(replies)

    async def ainvoke(self, _):
        return next(self.replies)
