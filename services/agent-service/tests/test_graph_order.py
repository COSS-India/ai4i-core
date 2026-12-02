"""No real LLM: a scripted model shows how the graph orders tool calls.

Turn 1 asks for two tool calls at once -> they run concurrently.
Turn 2 asks for one call that uses turn 1's output -> runs after them.
Turn 3 answers.
"""
import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.graph import builder, trace


class ScriptedLLM:
    def __init__(self, replies):
        self.replies = iter(replies)

    async def ainvoke(self, _messages):
        return next(self.replies)


def call(id_, code):
    return {"id": id_, "name": "execute_python", "args": {"code": code}}


SLOW = "import time; time.sleep(1); print({})"


@pytest.mark.asyncio
async def test_same_turn_calls_overlap_and_next_turn_waits(monkeypatch):
    monkeypatch.setattr(builder, "build_llm", lambda: ScriptedLLM([
        AIMessage("", tool_calls=[call("a", SLOW.format(1)), call("b", SLOW.format(2))]),
        AIMessage("", tool_calls=[call("c", "print(1 + 2)")]),
        AIMessage("The total is 3."),
    ]))
    graph = builder.build_graph()

    tracer = trace.ToolTraceHandler()
    result = await graph.ainvoke({"messages": [HumanMessage("add them")]}, config={"callbacks": [tracer]})

    turns = trace.decisions(result["messages"])
    assert [len(t["tool_calls"]) for t in turns] == [2, 1, 0]

    a, b, c = tracer.executions()
    assert a["start_ms"] < b["end_ms"] and b["start_ms"] < a["end_ms"]  # overlapped
    assert c["start_ms"] >= max(a["end_ms"], b["end_ms"])               # waited
    assert result["messages"][-1].content == "The total is 3."
