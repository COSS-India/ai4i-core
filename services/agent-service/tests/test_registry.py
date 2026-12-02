import pytest
from langchain_core.tools import tool

from app.graph.trace import ToolTraceHandler
from app.tools import registry


def test_tools_registered_with_descriptions():
    names = registry.names()
    assert "execute_python" in names
    assert "get_tenant_usage" in names
    for t in registry.all():
        assert t.description, f"{t.name} has no description; the LLM cannot choose it"


def test_schema_comes_from_signature():
    tool = next(t for t in registry.all() if t.name == "get_tenant_usage")
    assert "tenant_id" in tool.args


@pytest.mark.asyncio
async def test_calls_are_traced_by_callback():
    tracer = ToolTraceHandler()
    t = next(t for t in registry.all() if t.name == "execute_python")
    await t.ainvoke({"code": "print(2 + 2)"}, config={"callbacks": [tracer]})
    [run] = tracer.executions()
    assert run["tool"] == "execute_python"
    assert run["status"] == "ok"
    assert run["end_ms"] >= run["start_ms"]


def test_name_clash_between_origins_rejected():
    @tool
    def execute_python(code: str) -> str:
        """clash"""
        return code

    with pytest.raises(ValueError, match="already taken"):
        registry.add(execute_python, origin="someone_else")
