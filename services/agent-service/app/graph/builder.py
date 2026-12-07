"""POC question 2: how the agent picks tools and in what order they run.

The graph is the standard ReAct loop:

    START -> agent -> (tool calls?) -> tools -> agent -> ... -> END

* WHICH tools: the LLM decides. Every turn it gets the conversation plus the
  JSON schema and docstring of every registered tool, and replies with either
  a final answer or one or more tool calls. Nothing in our code ranks or
  routes tools; descriptions and the system prompt are the only levers.
* ORDER:
    - Tool calls returned in the SAME LLM turn are independent by the model's
      own judgement. ToolNode runs them concurrently, so there is no order
      between them (the trace shows they overlap).
    - Tool calls that depend on an earlier result come in a LATER turn,
      after the model has seen that result. That is the only sequencing.
* STOP: when the LLM replies without tool calls, or after AGENT_MAX_STEPS.
"""
from langchain_core.messages import SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from app.core.config import settings
from app.graph.prompts import SYSTEM_PROMPT
from app.tools import registry


def build_llm():
    llm = ChatOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key or "unused",
        model=settings.llm_model,
        temperature=settings.llm_temperature,
    )
    return llm.bind_tools(registry.all(), parallel_tool_calls=settings.llm_parallel_tool_calls)


def build_graph():
    llm = build_llm()

    async def agent(state: MessagesState) -> dict:
        response = await llm.ainvoke([SystemMessage(SYSTEM_PROMPT), *state["messages"]])
        if response.tool_calls:
            wanted = ", ".join(f"{c['name']}({c['args']})" for c in response.tool_calls)
            print(f"[llm turn  ] wants to call: {wanted}")
        else:
            print(f"[llm turn  ] final answer: {response.content}")
        return {"messages": [response]}

    graph = StateGraph(MessagesState)
    graph.add_node("agent", agent)
    # handle_tool_errors=True: any exception becomes an error ToolMessage, so
    # the LLM sees what failed and can retry or say so, instead of the run dying.
    graph.add_node("tools", ToolNode(registry.all(), handle_tool_errors=True))
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", tools_condition)  # -> "tools" or END
    graph.add_edge("tools", "agent")
    return graph.compile()
