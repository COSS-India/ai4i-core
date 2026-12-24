"""The tool node: one tool call, through the tool gateway or answered here (load_skill).

Run limits are counted on the shared GuardState, not in graph state: the tasks
of a parallel turn only see graph-state updates after all of them finish, so a
counter there could not stop the turn's extra calls. run_steps is the record a
resumed run rebuilds the counts from.
"""

import logging

from langchain_core.messages import ToolMessage
from langgraph.runtime import Runtime

from app.agent.context import RunContext
from app.agent.events import tool_completed_event, tool_error
from app.agent.guards import check_tool_limits, repeat_blocked
from app.agent.messages import args_hash
from app.agent.nodes.upstream import end_run_for
from app.agent.state import ToolTask
from app.clients import HTTPFailure, ResolvedSkill, ToolResult
from app.core import errors
from app.core.errors import RunTerminated
from app.core.limits import LOAD_SKILL_TOOL_NAME
from app.models import ERROR_CODE_MAX_CHARS, EXPOSED_NAME_MAX_CHARS

logger = logging.getLogger(__name__)

SKILL_NOT_FOUND_TEXT = "Skill not found"


async def _record_local(ctx: RunContext, call_id: str, name: str, status: str, code: str) -> None:
    await ctx.store.start_step(
        ctx.run_id,
        "tool",
        status=status,
        exposed_name=name[:EXPOSED_NAME_MAX_CHARS],
        tool_call_id=call_id,
        error_code=code,
        latency_ms=0,
        event=tool_completed_event(call_id, name, status, code),
    )


def claim_call(ctx: RunContext, key: tuple[str, str], *, retry: bool) -> bool:
    """Count the call against the run's limits; False when it repeats too often.

    Must stay free of awaits: parallel tasks check and increment atomically
    on the one event loop."""
    gs = ctx.guard.state
    if not retry and repeat_blocked(gs, key):
        return False
    check_tool_limits(gs)
    gs.totals.tool_calls += 1
    if not retry:
        gs.call_counts[key] = gs.call_counts.get(key, 0) + 1
    return True


def _load_skill(ctx: RunContext, args: dict) -> tuple[ToolResult, ResolvedSkill | None]:
    wanted = args.get("name")
    skills = {s.name: s for s in ctx.guard.state.agent.skills}
    skill = skills.get(wanted) if isinstance(wanted, str) else None
    if skill is None:
        return ToolResult("error", SKILL_NOT_FOUND_TEXT, False, errors.SKILL_NOT_FOUND, 0), None
    return ToolResult("ok", skill.content, False, None, 0), skill


async def _call_gateway(ctx: RunContext, seq: int, call_id: str, name: str, args: dict) -> ToolResult:
    """Run the tool through the gateway; a failed request closes the step and ends the run."""
    body = {"run_id": str(ctx.run_id), "tool_call_id": call_id, "exposed_name": name, "arguments": args}
    try:
        result = await ctx.clients.call_tool(ctx.token, body, ctx.root_context)
    except HTTPFailure as failure:
        error_code = (failure.code or errors.UPSTREAM_ERROR)[:ERROR_CODE_MAX_CHARS]
        await ctx.store.finish_step(
            ctx.run_id, seq, status="error", error_code=error_code, totals=ctx.guard.state.totals,
            events=(tool_completed_event(call_id, name, "error", error_code),),
        )
        await end_run_for(ctx, failure, "Tool call")
    return result


def _result_text(result: ToolResult) -> str:
    """What the model sees of a gateway result; a suspended agent ends the run."""
    if result.error_code == errors.AGENT_SUSPENDED:
        raise RunTerminated("failed", errors.AGENT_SUSPENDED, "Agent was suspended.")
    if result.status == "ok":
        return result.content
    return tool_error(result.error_code or errors.UPSTREAM_ERROR, result.content)


async def _result_lost(ctx: RunContext, call_id: str, name: str, side_effect: str, prior: list) -> bool:
    """Close the steps a dead worker left unfinished; True when the call must not be repeated."""
    if not prior:
        return False
    # Started on a worker that died with no saved result: never repeat a write;
    # a read gets one retry.
    if side_effect == "write" or len(prior) >= 2:
        await ctx.store.close_unfinished_tool_steps(
            ctx.run_id, call_id, "unknown", errors.TOOL_RESULT_UNKNOWN,
            event=tool_completed_event(call_id, name, "unknown", errors.TOOL_RESULT_UNKNOWN),
        )
        return True
    await ctx.store.close_unfinished_tool_steps(ctx.run_id, call_id, "abandoned", None)
    return False


async def tool_node(task: ToolTask, runtime: Runtime[RunContext]) -> dict:
    ctx = runtime.context
    gs = ctx.guard.state
    call = task["call"]
    call_id, name = call["id"], call["name"]

    def reply(content: str) -> dict:
        return {"messages": [ToolMessage(content=content, tool_call_id=call_id, name=name)]}

    await ctx.guard.check_run()

    if task["invalid"]:
        await _record_local(ctx, call_id, name, "error", errors.INVALID_ARGUMENTS)
        return reply(tool_error(errors.INVALID_ARGUMENTS, "Tool arguments must be a JSON object."))
    # load_skill counts as a read tool call (same limits, repeat guard and
    # crash handling) but is answered here, not by the tool gateway.
    loads_skill = name == LOAD_SKILL_TOOL_NAME and bool(gs.agent.skills)
    tool = None if loads_skill else next((t for t in gs.agent.tools if t.exposed_name == name), None)
    if tool is None and not loads_skill:
        await _record_local(ctx, call_id, name, "error", errors.TOOL_NOT_BOUND)
        return reply(tool_error(errors.TOOL_NOT_BOUND, f"No tool named '{name}' is available."))
    side_effect = "read" if loads_skill else tool.side_effect

    key = (name, args_hash(call["args"]))
    prior = [r for r in await ctx.store.tool_steps_for_call(ctx.run_id, call_id) if r.status != "blocked"]
    if await _result_lost(ctx, call_id, name, side_effect, prior):
        return reply(tool_error(
            errors.TOOL_RESULT_UNKNOWN,
            "This tool call was started but its result was lost. It was not repeated; "
            "its effect is unknown.",
        ))

    if not claim_call(ctx, key, retry=bool(prior)):
        await ctx.store.start_step(
            ctx.run_id, "tool", status="blocked", exposed_name=name, tool_call_id=call_id,
            args_hash=key[1], error_code=errors.LIMIT_REPEAT, latency_ms=0,
            event=tool_completed_event(call_id, name, "blocked", errors.LIMIT_REPEAT),
        )
        return reply(tool_error(
            errors.LIMIT_REPEAT,
            f"Identical call to '{name}' already made {gs.limits['max_same_call_repeats'] + 1} times; "
            "not executed. Use the earlier result or change the arguments.",
        ))

    seq = await ctx.store.start_step(
        ctx.run_id, "tool", totals=gs.totals, exposed_name=name, tool_call_id=call_id, args_hash=key[1],
        event=("step.tool.started", {"tool_call_id": call_id, "exposed_name": name, "status": "started"}),
    )
    extra: dict = {}
    if loads_skill:
        result, skill = _load_skill(ctx, call["args"])
        extra["skill"] = skill.name if skill else None
    else:
        result = await _call_gateway(ctx, seq, call_id, name, call["args"])
    status = "ok" if result.status == "ok" else "error"
    await ctx.store.finish_step(
        ctx.run_id, seq, status=status, error_code=result.error_code, latency_ms=result.latency_ms,
        totals=gs.totals,
        events=(tool_completed_event(call_id, name, status, result.error_code, result.latency_ms, **extra),),
    )
    if loads_skill:
        logger.info("Run %s loaded skill %s", ctx.run_id, extra["skill"] or "(unknown name)")
        return reply(result.content)
    return reply(_result_text(result))
