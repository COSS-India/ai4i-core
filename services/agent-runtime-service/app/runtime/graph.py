"""ReAct graph: llm ⇄ tool, compiled per run from the resolved agent spec.

Each tool call of an LLM turn is its own task (``Send``), so the tasks of a
parallel turn run concurrently and each finished task's write is saved to the
checkpointer on its own. After a worker crash LangGraph re-runs only the tasks
without a saved write; run_steps tells those apart (§6.3 crash semantics).
"""

import logging
from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Send
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace import SpanKind, Status, StatusCode

from app.clients import Clients, HTTPFailure, ResolvedTool
from app.core import errors, semconv
from app.core.errors import RunTerminated
from app.repositories.runs import RunStore
from app.runtime.guards import Guard, check_tool_limits, repeat_blocked
from app.runtime.messages import args_hash, from_openai_assistant, to_openai

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(semconv.TRACER_NAME)


class AgentState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


class ToolTask(TypedDict):
    call: dict
    invalid: bool


def tool_error(code: str, message: str) -> str:
    return f"ERROR {code}: {message}"


@dataclass
class RunBindings:
    """Everything the nodes need for one run."""

    run_id: Any
    token: str
    store: RunStore
    clients: Clients
    guard: Guard
    root_context: Context
    trace_id: str
    input_pending: bool


def tools_payload(tools: list[ResolvedTool]) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {"name": t.exposed_name, "description": t.description, "parameters": t.input_schema},
        }
        for t in tools
    ]


def build_llm_payload(bindings: RunBindings, messages: list[AnyMessage]) -> dict:
    state = bindings.guard.state
    agent = state.agent
    llm = agent.spec.get("llm") or {}
    remaining_output = state.limits["max_output_tokens"] - state.totals.output_tokens
    max_tokens = min(int(llm["max_tokens"]), remaining_output) if llm.get("max_tokens") else remaining_output
    payload: dict = {
        "model": agent.model_service_id,
        "messages": to_openai(messages, agent.spec.get("instructions") or ""),
        "max_tokens": max_tokens,
        "stream": False,
    }
    if llm.get("temperature") is not None:
        payload["temperature"] = llm["temperature"]
    if agent.tools:
        payload["tools"] = tools_payload(agent.tools)
        if agent.supports_parallel_tool_calls:
            payload["parallel_tool_calls"] = bool(llm.get("parallel_tool_calls", False))
    return payload


def route_after_llm(state: AgentState):
    last = state["messages"][-1]
    if not isinstance(last, AIMessage):
        return END
    sends = [Send("tool", ToolTask(call=dict(c), invalid=False)) for c in last.tool_calls]
    sends += [Send("tool", ToolTask(call=dict(c), invalid=True)) for c in last.invalid_tool_calls]
    return sends or END


class ReactGraph:
    def __init__(self, bindings: RunBindings):
        self.b = bindings
        self.tools = {t.exposed_name: t for t in bindings.guard.state.agent.tools}

    def compile(self, checkpointer):
        graph = StateGraph(AgentState)
        graph.add_node("llm", self.llm_node)
        graph.add_node("tool", self.tool_node)
        graph.add_edge(START, "llm")
        graph.add_conditional_edges("llm", route_after_llm, ["tool", END])
        graph.add_edge("tool", "llm")
        return graph.compile(checkpointer=checkpointer)

    # ── llm ───────────────────────────────────────────────────────────────
    async def _auth_or_upstream_failure(self, failure: HTTPFailure, what: str) -> None:
        if failure.status_code in (401, 403):
            # Cancellation or suspension revoke the run token; those end the run with their own status.
            await self.b.guard.explain_auth_failure()
        if failure.code == errors.BUDGET_EXHAUSTED:
            raise RunTerminated("failed", errors.BUDGET_EXHAUSTED, "Budget exhausted.")
        if failure.code == errors.QUOTA_EXCEEDED:
            raise RunTerminated("failed", errors.QUOTA_EXCEEDED, "Quota exceeded.")
        raise RunTerminated("failed", errors.UPSTREAM_ERROR, f"{what} failed: {failure}")

    async def llm_node(self, state: AgentState) -> dict:
        b = self.b
        gs = b.guard.state
        if b.input_pending:
            # The input is in the checkpoint now; drop the copy on the runs row.
            await b.store.clear_input(b.run_id)
            b.input_pending = False
        await b.guard.before_llm()
        gs.totals.steps += 1
        payload = build_llm_payload(b, state["messages"])
        model = gs.agent.model_service_id
        with tracer.start_as_current_span(
            semconv.SPAN_CHAT.format(model=model), context=b.root_context, kind=SpanKind.CLIENT
        ) as span:
            span.set_attribute(semconv.ATTR_OPERATION_NAME, semconv.OP_CHAT)
            span.set_attribute(semconv.ATTR_REQUEST_MODEL, model)
            span.set_attribute(semconv.ATTR_REQUEST_MAX_TOKENS, payload["max_tokens"])
            if "temperature" in payload:
                span.set_attribute(semconv.ATTR_REQUEST_TEMPERATURE, payload["temperature"])
            span.set_attribute(semconv.ATTR_RUN_ID, str(b.run_id))
            span.set_attribute(semconv.ATTR_TENANT_ID, gs.tenant_id)
            span.set_attribute(semconv.ATTR_PLATFORM_TENANT_ID, str(gs.tenant_id))
            span.set_attribute(semconv.ATTR_CORRELATION_ID, b.trace_id)
            span_id = f"{span.get_span_context().span_id:016x}"
            seq = await b.store.start_step(b.run_id, "llm", totals=gs.totals, span_id=span_id)
            try:
                result = await b.clients.chat(b.token, payload, trace.set_span_in_context(span))
            except HTTPFailure as failure:
                span.set_status(Status(StatusCode.ERROR))
                span.set_attribute(semconv.ATTR_ERROR_CODE, failure.code or str(failure.status_code))
                await b.store.finish_step(
                    b.run_id, seq, status="error", error_code=(failure.code or errors.UPSTREAM_ERROR)[:64],
                    totals=gs.totals,
                )
                await self._auth_or_upstream_failure(failure, "LLM call")
            span.set_attribute(semconv.ATTR_USAGE_INPUT_TOKENS, result.input_tokens)
            span.set_attribute(semconv.ATTR_USAGE_OUTPUT_TOKENS, result.output_tokens)
            if result.finish_reason:
                span.set_attribute(semconv.ATTR_RESPONSE_FINISH_REASONS, [result.finish_reason])

        gs.totals.input_tokens += result.input_tokens
        gs.totals.output_tokens += result.output_tokens
        ai = from_openai_assistant(result.message, f"s{seq}_")
        events = [
            (
                "step.llm.completed",
                {
                    "step": seq,
                    "input_tokens": result.input_tokens,
                    "output_tokens": result.output_tokens,
                    "latency_ms": result.latency_ms,
                    "tool_calls": len(ai.tool_calls) + len(ai.invalid_tool_calls),
                },
            )
        ]
        if ai.content:
            events.append(("message.delta", {"role": "assistant", "content": ai.content}))
        await b.store.finish_step(
            b.run_id,
            seq,
            status="ok",
            latency_ms=result.latency_ms,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            totals=gs.totals,
            events=tuple(events),
        )
        return {"messages": [ai]}

    # ── tool ──────────────────────────────────────────────────────────────
    async def _record_local(self, call_id: str, name: str, status: str, code: str) -> None:
        await self.b.store.start_step(
            self.b.run_id,
            "tool",
            status=status,
            exposed_name=name[:64],
            tool_call_id=call_id,
            error_code=code,
            latency_ms=0,
            event=(
                "step.tool.completed",
                {"tool_call_id": call_id, "exposed_name": name, "status": status, "error_code": code, "latency_ms": 0},
            ),
        )

    async def tool_node(self, task: ToolTask) -> dict:
        b = self.b
        gs = b.guard.state
        call = task["call"]
        call_id, name = call["id"], call["name"]

        def reply(content: str) -> dict:
            return {"messages": [ToolMessage(content=content, tool_call_id=call_id, name=name)]}

        await b.guard.check_run()

        if task["invalid"]:
            await self._record_local(call_id, name, "error", errors.INVALID_ARGUMENTS)
            return reply(tool_error(errors.INVALID_ARGUMENTS, "Tool arguments must be a JSON object."))
        tool = self.tools.get(name)
        if tool is None:
            await self._record_local(call_id, name, "error", errors.TOOL_NOT_BOUND)
            return reply(tool_error(errors.TOOL_NOT_BOUND, f"No tool named '{name}' is available."))

        key = (name, args_hash(call["args"]))
        prior = [r for r in await b.store.tool_steps_for_call(b.run_id, call_id) if r.status != "blocked"]
        if prior and (tool.side_effect == "write" or len(prior) >= 2):
            # Started on a worker that died with no saved result: never repeat a write;
            # a read gets one retry.
            await b.store.close_unfinished_tool_steps(
                b.run_id, call_id, "unknown", errors.TOOL_RESULT_UNKNOWN,
                event=("step.tool.completed",
                       {"tool_call_id": call_id, "exposed_name": name, "status": "unknown",
                        "error_code": errors.TOOL_RESULT_UNKNOWN, "latency_ms": 0}),
            )
            return reply(tool_error(
                errors.TOOL_RESULT_UNKNOWN,
                "This tool call was started but its result was lost. It was not repeated; "
                "its effect is unknown.",
            ))
        if prior:
            await b.store.close_unfinished_tool_steps(b.run_id, call_id, "abandoned", None)

        # No await from here to the counter updates: parallel tasks check and
        # increment atomically on the one event loop.
        if not prior and repeat_blocked(gs, key):
            blocked = True
        else:
            blocked = False
            check_tool_limits(gs)
            gs.totals.tool_calls += 1
            if not prior:
                gs.call_counts[key] = gs.call_counts.get(key, 0) + 1

        if blocked:
            await b.store.start_step(
                b.run_id, "tool", status="blocked", exposed_name=name, tool_call_id=call_id,
                args_hash=key[1], error_code=errors.LIMIT_REPEAT, latency_ms=0,
                event=("step.tool.completed",
                       {"tool_call_id": call_id, "exposed_name": name, "status": "blocked",
                        "error_code": errors.LIMIT_REPEAT, "latency_ms": 0}),
            )
            return reply(tool_error(
                errors.LIMIT_REPEAT,
                f"Identical call to '{name}' already made {gs.limits['max_same_call_repeats'] + 1} times; "
                "not executed. Use the earlier result or change the arguments.",
            ))

        seq = await b.store.start_step(
            b.run_id, "tool", totals=gs.totals, exposed_name=name, tool_call_id=call_id, args_hash=key[1],
            event=("step.tool.started", {"tool_call_id": call_id, "exposed_name": name, "status": "started"}),
        )
        body = {"run_id": str(b.run_id), "tool_call_id": call_id, "exposed_name": name, "arguments": call["args"]}
        try:
            result = await b.clients.call_tool(
                b.token, body, b.root_context, read_only=tool.side_effect == "read"
            )
        except HTTPFailure as failure:
            await b.store.finish_step(
                b.run_id, seq, status="error", error_code=(failure.code or errors.UPSTREAM_ERROR)[:64],
                totals=gs.totals,
                events=(("step.tool.completed",
                         {"tool_call_id": call_id, "exposed_name": name, "status": "error",
                          "error_code": (failure.code or errors.UPSTREAM_ERROR)[:64], "latency_ms": 0}),),
            )
            await self._auth_or_upstream_failure(failure, "Tool call")
        status = "ok" if result.status == "ok" else "error"
        await b.store.finish_step(
            b.run_id, seq, status=status, error_code=result.error_code, latency_ms=result.latency_ms,
            totals=gs.totals,
            events=(("step.tool.completed",
                     {"tool_call_id": call_id, "exposed_name": name, "status": status,
                      "error_code": result.error_code, "latency_ms": result.latency_ms}),),
        )
        if result.error_code == errors.AGENT_SUSPENDED:
            raise RunTerminated("failed", errors.AGENT_SUSPENDED, "Agent was suspended.")
        if status == "ok":
            return reply(result.content)
        return reply(tool_error(result.error_code or errors.UPSTREAM_ERROR, result.content))
