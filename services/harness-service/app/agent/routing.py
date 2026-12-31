"""Edges out of the llm node: one tool task per call, or the end of the run."""

from langchain_core.messages import AIMessage
from langgraph.graph import END
from langgraph.types import Send

from app.agent.state import TOOL_NODE, AgentState, ToolTask


def route_after_llm(state: AgentState):
    last = state["messages"][-1]
    if not isinstance(last, AIMessage):
        return END
    sends = [Send(TOOL_NODE, ToolTask(call=dict(c), invalid=False)) for c in last.tool_calls]
    sends += [Send(TOOL_NODE, ToolTask(call=dict(c), invalid=True)) for c in last.invalid_tool_calls]
    return sends or END
