"""POC question 3: multiple agents instead of one.

Same ReAct mechanics as graph/builder.py, but the tool set is split across
two specialist agents, and a supervisor decides which one handles each turn:

    START -> supervisor -> (route) -> billing_agent -> supervisor -> ...
                              |-----> tenant_agent  -> supervisor -> ...
                              |-----> finish -> END

Each specialist is its own compiled ReAct subgraph (agent -> tools -> agent
..., identical shape to graph/builder.py) with a narrower tool list and its
own system prompt, so it only ever sees and calls the tools for its domain.
The supervisor never calls a tool itself; each round it reads the
conversation so far (including whatever a specialist just answered) and
decides: hand off to "billing", hand off to "tenant", or "finish" by writing
the final answer itself. `route_log` records that sequence of decisions so a
caller can see which agent handled which part of the question.
"""
import operator
from typing import Annotated, Literal, Optional

from fastapi import FastAPI
from langchain_core.messages import AIMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from pydantic import BaseModel, Field

from app.core.config import settings
from app.tools.admin_apis import (
    get_model_consumption,
    get_tenant,
    get_tenant_consumption,
    get_tenant_usage,
    get_usage_summary,
    list_tenant_audit_logs,
    list_tenants,
    list_tiers,
)
from app.tools.python_exec import execute_python

BILLING_TOOLS = [
    get_usage_summary, get_tenant_usage, list_tiers,
    get_model_consumption, get_tenant_consumption, execute_python,
]
TENANT_TOOLS = [list_tenants, get_tenant, list_tenant_audit_logs]

BILLING_PROMPT = """You are the billing specialist for the AI Switch admin assistant.
Your tools cover budgets, quotas, tiers and usage/consumption numbers only.
The question you're shown may be broader than that - answer the part your
tools cover, using them for every fact. If it needs something outside your
tools (e.g. a tenant_id you don't already have), say exactly what's missing
instead of refusing the whole question or guessing.
Use execute_python for arithmetic or aggregation over tool results.
If a tool returns an error, say what failed instead of inventing an answer."""

TENANT_PROMPT = """You are the tenant specialist for the AI Switch admin assistant.
Your tools cover tenant identity, status and audit logs only.
The question you're shown may be broader than that - answer the part your
tools cover (for example, resolving a tenant name to its tenant_id, or its
status), using them for every fact. If it needs something outside your tools
(e.g. budget or usage numbers), say exactly what's missing instead of
refusing the whole question.
If a tool returns an error, say what failed instead of inventing an answer."""

SUPERVISOR_PROMPT = """You coordinate two specialist agents for the AI Switch admin assistant:
- "billing": budgets, quotas, tiers, usage and consumption numbers.
- "tenant": tenant identity, status and audit logs (who did what, and why).

Given the conversation so far, decide which specialist should act next, or
"finish" once enough has been found to fully answer the question. When you
finish, write the final answer yourself, combining what the specialists
found - do not just repeat their raw output.

Never send the same specialist twice in a row. If a specialist's last reply
didn't move the question forward (it had nothing useful, or said something
is outside its tools), route to the OTHER specialist next; if both have
already tried and neither can supply what's missing, finish and say plainly
what you couldn't find."""


class MultiAgentState(MessagesState):
    next: str
    route_log: Annotated[list[str], operator.add]


# Circuit breaker, independent of whether the supervisor follows its prompt:
# routing is an LLM judgement call each round, so nothing in the graph itself
# stops it from bouncing between specialists forever. Cap it and force a
# finish, rather than let recursion_limit kill the run with a stack trace.
MAX_SUPERVISOR_ROUNDS = 6


class Route(BaseModel):
    next: Literal["billing", "tenant", "finish"]
    answer: Optional[str] = Field(
        default=None, description="Final answer to the user; only set when next is 'finish'.")


def _build_llm(tools: list):
    return ChatOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key or "unused",
        model=settings.llm_model,
        temperature=settings.llm_temperature,
    ).bind_tools(tools, parallel_tool_calls=settings.llm_parallel_tool_calls)


def _build_specialist(name: str, tools: list, system_prompt: str):
    """A standalone ReAct loop, same shape as graph/builder.py's build_graph,
    scoped to one tool subset. Runs to a final (non-tool-call) answer, then
    control returns to the supervisor."""
    llm = _build_llm(tools)

    async def agent(state: MessagesState) -> dict:
        response = await llm.ainvoke([SystemMessage(system_prompt), *state["messages"]])
        if response.tool_calls:
            wanted = ", ".join(f"{c['name']}({c['args']})" for c in response.tool_calls)
            print(f"[{name:<7}] wants to call: {wanted}")
        else:
            print(f"[{name:<7}] answer: {response.content}")
        return {"messages": [response]}

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent)
    graph.add_node("tools", ToolNode(tools, handle_tool_errors=True))
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", tools_condition)
    graph.add_edge("tools", "agent")
    return graph.compile()


def build_multi_agent_graph():
    billing_agent = _build_specialist("billing", BILLING_TOOLS, BILLING_PROMPT)
    tenant_agent = _build_specialist("tenant", TENANT_TOOLS, TENANT_PROMPT)
    supervisor_llm = ChatOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key or "unused",
        model=settings.llm_model,
        temperature=settings.llm_temperature,
    ).with_structured_output(Route)

    async def supervisor(state: MultiAgentState) -> dict:
        route_log = state.get("route_log", [])
        if len(route_log) >= MAX_SUPERVISOR_ROUNDS:
            print(f"[supervisor] -> finish (hit {MAX_SUPERVISOR_ROUNDS}-round cap)")
            return {
                "next": "finish",
                "route_log": ["finish"],
                "messages": [AIMessage(
                    "I couldn't settle this after checking with both specialists "
                    f"({MAX_SUPERVISOR_ROUNDS} rounds) - please rephrase or narrow the question."
                )],
            }

        route = await supervisor_llm.ainvoke([SystemMessage(SUPERVISOR_PROMPT), *state["messages"]])
        print(f"[supervisor] -> {route.next}")
        update: dict = {"next": route.next, "route_log": [route.next]}
        if route.next == "finish":
            update["messages"] = [AIMessage(route.answer or "")]
        return update

    graph = StateGraph(MultiAgentState)
    graph.add_node("supervisor", supervisor)
    graph.add_node("billing_agent", billing_agent)
    graph.add_node("tenant_agent", tenant_agent)
    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges("supervisor", lambda s: s["next"], {
        "billing": "billing_agent", "tenant": "tenant_agent", "finish": END,
    })
    graph.add_edge("billing_agent", "supervisor")
    graph.add_edge("tenant_agent", "supervisor")
    return graph.compile()


def get_multi_agent_graph(app: FastAPI):
    if getattr(app.state, "multi_agent_graph", None) is None:
        app.state.multi_agent_graph = build_multi_agent_graph()
    return app.state.multi_agent_graph
