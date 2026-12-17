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

from app.clients import Clients, HTTPFailure, ResolvedSkill, ResolvedTool, ToolResult
from app.core import errors, semconv
from app.core.errors import RunTerminated
from app.repositories.runs import RunStore
from app.runtime.guards import Guard, check_tool_limits, repeat_blocked
from app.runtime.messages import args_hash, from_openai_assistant, to_openai

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(semconv.TRACER_NAME)


# Built-in function the harness gives an agent that has skills; it never goes
# through the tool gateway.
LOAD_SKILL = "load_skill"
SKILL_NOT_FOUND_TEXT = "Skill not found"


class AgentState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


class ToolTask(TypedDict):
    call: dict
    invalid: bool


_TOOL_COMPLETED = "step.tool.completed"


def tool_completed_event(
    call_id: str, name: str, status: str, error_code: str | None, latency_ms: int | None = 0, **extra: Any
) -> tuple[str, dict]:
    """The event that closes a tool step; ``extra`` adds fields only some tools report."""
    return (
        _TOOL_COMPLETED,
        {
            "tool_call_id": call_id,
            "exposed_name": name,
            "status": status,
            "error_code": error_code,
            "latency_ms": latency_ms,
            **extra,
        },
    )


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


def skills_block(skills: list[ResolvedSkill]) -> str:
    """One line per skill (name and description only), and when to load one."""
    lines = "\n".join(f"- {s.name}: {' '.join(s.description.split())}" for s in skills)
    return (
        f"<available_skills>\n{lines}\n</available_skills>\n"
        f"When a task matches one of these skills, call {LOAD_SKILL}(name) to load its "
        "instructions before answering."
    )


def system_prompt(instructions: str, skills: list[ResolvedSkill]) -> str:
    if not skills:
        return instructions
    return f"{instructions}\n\n{skills_block(skills)}" if instructions else skills_block(skills)


def load_skill_function(skills: list[ResolvedSkill]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": LOAD_SKILL,
            "description": "Load the full instructions of one of the available skills.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string", "enum": [s.name for s in skills]}},
                "required": ["name"],
                "additionalProperties": False,
            },
        },
    }


def build_llm_payload(bindings: RunBindings, messages: list[AnyMessage]) -> dict:
    state = bindings.guard.state
    agent = state.agent
    llm = agent.spec.get("llm") or {}
    remaining_output = state.limits["max_output_tokens"] - state.totals.output_tokens
    max_tokens = min(int(llm["max_tokens"]), remaining_output) if llm.get("max_tokens") else remaining_output
    payload: dict = {
        "model": agent.model_service_id,
        "messages": to_openai(messages, system_prompt(agent.spec.get("instructions") or "", agent.skills)),
        "max_tokens": max_tokens,
        "stream": False,
    }
    if llm.get("temperature") is not None:
        payload["temperature"] = llm["temperature"]
    tools = tools_payload(agent.tools)
    if agent.skills:
        tools.append(load_skill_function(agent.skills))
    if tools:
        payload["tools"] = tools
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
        self.skills = {s.name: s for s in bindings.guard.state.agent.skills}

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
            event=tool_completed_event(call_id, name, status, code),
        )

    def _claim_call(self, key: tuple[str, str], *, retry: bool) -> bool:
        """Count the call against the run's limits; False when it repeats too often.

        Must stay free of awaits: parallel tasks check and increment atomically
        on the one event loop."""
        gs = self.b.guard.state
        if not retry and repeat_blocked(gs, key):
            return False
        check_tool_limits(gs)
        gs.totals.tool_calls += 1
        if not retry:
            gs.call_counts[key] = gs.call_counts.get(key, 0) + 1
        return True

    def _load_skill(self, args: dict) -> tuple[ToolResult, ResolvedSkill | None]:
        wanted = args.get("name")
        skill = self.skills.get(wanted) if isinstance(wanted, str) else None
        if skill is None:
            return ToolResult("error", SKILL_NOT_FOUND_TEXT, False, errors.SKILL_NOT_FOUND, 0), None
        return ToolResult("ok", skill.content, False, None, 0), skill

    async def _call_gateway(self, seq: int, call_id: str, name: str, args: dict) -> ToolResult:
        """Run the tool through the gateway; a failed request closes the step and ends the run."""
        b = self.b
        body = {"run_id": str(b.run_id), "tool_call_id": call_id, "exposed_name": name, "arguments": args}
        try:
            result = await b.clients.call_tool(b.token, body, b.root_context)
        except HTTPFailure as failure:
            error_code = (failure.code or errors.UPSTREAM_ERROR)[:64]
            await b.store.finish_step(
                b.run_id, seq, status="error", error_code=error_code, totals=b.guard.state.totals,
                events=(tool_completed_event(call_id, name, "error", error_code),),
            )
            await self._auth_or_upstream_failure(failure, "Tool call")
        return result

    @staticmethod
    def _result_text(result: ToolResult) -> str:
        """What the model sees of a gateway result; a suspended agent ends the run."""
        if result.error_code == errors.AGENT_SUSPENDED:
            raise RunTerminated("failed", errors.AGENT_SUSPENDED, "Agent was suspended.")
        if result.status == "ok":
            return result.content
        return tool_error(result.error_code or errors.UPSTREAM_ERROR, result.content)

    async def _result_lost(self, call_id: str, name: str, side_effect: str, prior: list) -> bool:
        """Close the steps a dead worker left unfinished; True when the call must not be repeated."""
        b = self.b
        if not prior:
            return False
        # Started on a worker that died with no saved result: never repeat a write;
        # a read gets one retry.
        if side_effect == "write" or len(prior) >= 2:
            await b.store.close_unfinished_tool_steps(
                b.run_id, call_id, "unknown", errors.TOOL_RESULT_UNKNOWN,
                event=tool_completed_event(call_id, name, "unknown", errors.TOOL_RESULT_UNKNOWN),
            )
            return True
        await b.store.close_unfinished_tool_steps(b.run_id, call_id, "abandoned", None)
        return False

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
        # load_skill counts as a read tool call (same limits, repeat guard and
        # crash handling) but is answered here, not by the tool gateway.
        loads_skill = name == LOAD_SKILL and bool(self.skills)
        tool = None if loads_skill else self.tools.get(name)
        if tool is None and not loads_skill:
            await self._record_local(call_id, name, "error", errors.TOOL_NOT_BOUND)
            return reply(tool_error(errors.TOOL_NOT_BOUND, f"No tool named '{name}' is available."))
        side_effect = "read" if loads_skill else tool.side_effect

        key = (name, args_hash(call["args"]))
        prior = [r for r in await b.store.tool_steps_for_call(b.run_id, call_id) if r.status != "blocked"]
        if await self._result_lost(call_id, name, side_effect, prior):
            return reply(tool_error(
                errors.TOOL_RESULT_UNKNOWN,
                "This tool call was started but its result was lost. It was not repeated; "
                "its effect is unknown.",
            ))

        if not self._claim_call(key, retry=bool(prior)):
            await b.store.start_step(
                b.run_id, "tool", status="blocked", exposed_name=name, tool_call_id=call_id,
                args_hash=key[1], error_code=errors.LIMIT_REPEAT, latency_ms=0,
                event=tool_completed_event(call_id, name, "blocked", errors.LIMIT_REPEAT),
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
        extra: dict = {}
        if loads_skill:
            result, skill = self._load_skill(call["args"])
            extra["skill"] = skill.name if skill else None
        else:
            result = await self._call_gateway(seq, call_id, name, call["args"])
        status = "ok" if result.status == "ok" else "error"
        await b.store.finish_step(
            b.run_id, seq, status=status, error_code=result.error_code, latency_ms=result.latency_ms,
            totals=gs.totals,
            events=(tool_completed_event(call_id, name, status, result.error_code, result.latency_ms, **extra),),
        )
        if loads_skill:
            logger.info("Run %s loaded skill %s", b.run_id, extra["skill"] or "(unknown name)")
            return reply(result.content)
        return reply(self._result_text(result))
