"""The llm node: one chat completion through the inference proxy, recorded as a step."""

from langgraph.runtime import Runtime
from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode

from app.agent.context import RunContext
from app.agent.messages import from_openai_assistant
from app.agent.nodes.upstream import end_run_for
from app.agent.prompts import build_llm_payload
from app.agent.state import AgentState
from app.clients import HTTPFailure
from app.core import errors, semconv
from app.models import ERROR_CODE_MAX_CHARS

tracer = trace.get_tracer(semconv.TRACER_NAME)


async def llm_node(state: AgentState, runtime: Runtime[RunContext]) -> dict:
    ctx = runtime.context
    gs = ctx.guard.state
    if ctx.input_pending:
        # The input is in the checkpoint now; drop the copy on the runs row.
        await ctx.store.clear_input(ctx.run_id)
        ctx.input_pending = False
    await ctx.guard.before_llm()
    gs.totals.steps += 1
    payload = build_llm_payload(gs, state["messages"])
    model = gs.agent.model_service_id
    with tracer.start_as_current_span(
        semconv.SPAN_CHAT.format(model=model), context=ctx.root_context, kind=SpanKind.CLIENT
    ) as span:
        span.set_attribute(semconv.ATTR_OPERATION_NAME, semconv.OP_CHAT)
        span.set_attribute(semconv.ATTR_REQUEST_MODEL, model)
        span.set_attribute(semconv.ATTR_REQUEST_MAX_TOKENS, payload["max_tokens"])
        if "temperature" in payload:
            span.set_attribute(semconv.ATTR_REQUEST_TEMPERATURE, payload["temperature"])
        span.set_attribute(semconv.ATTR_RUN_ID, str(ctx.run_id))
        span.set_attribute(semconv.ATTR_TENANT_ID, gs.tenant_id)
        span.set_attribute(semconv.ATTR_PLATFORM_TENANT_ID, str(gs.tenant_id))
        span.set_attribute(semconv.ATTR_CORRELATION_ID, ctx.trace_id)
        span_id = f"{span.get_span_context().span_id:016x}"
        seq = await ctx.store.start_step(ctx.run_id, "llm", totals=gs.totals, span_id=span_id)
        try:
            result = await ctx.clients.chat(ctx.token, payload, trace.set_span_in_context(span))
        except HTTPFailure as failure:
            span.set_status(Status(StatusCode.ERROR))
            span.set_attribute(semconv.ATTR_ERROR_CODE, failure.code or str(failure.status_code))
            await ctx.store.finish_step(
                ctx.run_id, seq, status="error", error_code=(failure.code or errors.UPSTREAM_ERROR)[:ERROR_CODE_MAX_CHARS],
                totals=gs.totals,
            )
            await end_run_for(ctx, failure, "LLM call")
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
    await ctx.store.finish_step(
        ctx.run_id,
        seq,
        status="ok",
        latency_ms=result.latency_ms,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        totals=gs.totals,
        events=tuple(events),
    )
    return {"messages": [ai]}
