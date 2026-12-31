"""ReAct graph: llm ⇄ tool, compiled once; each run passes its own RunContext.

Each tool call of an LLM turn is its own task (``Send``), so the tasks of a
parallel turn run concurrently and each finished task's write is saved to the
checkpointer on its own. After a worker crash LangGraph re-runs only the tasks
without a saved write; run_steps tells those apart (§6.3 crash semantics).

Node names and the state's channels are part of every saved checkpoint:
renaming them breaks resuming runs and continuing threads.
"""

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from app.agent.context import RunContext
from app.agent.nodes.llm import llm_node
from app.agent.nodes.tool import tool_node
from app.agent.routing import route_after_llm
from app.agent.state import LLM_NODE, TOOL_NODE, AgentState


def build_graph(checkpointer: BaseCheckpointSaver):
    graph = StateGraph(AgentState, context_schema=RunContext)
    graph.add_node(LLM_NODE, llm_node)
    graph.add_node(TOOL_NODE, tool_node)
    graph.add_edge(START, LLM_NODE)
    graph.add_conditional_edges(LLM_NODE, route_after_llm, [TOOL_NODE, END])
    graph.add_edge(TOOL_NODE, LLM_NODE)
    return graph.compile(checkpointer=checkpointer)
