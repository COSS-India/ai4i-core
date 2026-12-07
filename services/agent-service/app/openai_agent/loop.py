"""The OpenAI agent: a plain tool-calling loop over /chat/completions.

Same behaviour as the LangGraph agent (graph/builder.py), without LangChain:

    messages -> LLM -> (tool calls?) -> run them -> append results -> LLM -> ... -> answer

* WHICH tools: the LLM decides from the definitions in openai_agent/tools.py.
* ORDER: calls returned in the same turn run concurrently (asyncio.gather);
  a call that needs an earlier result comes in a later turn.
* STOP: the LLM answers without tool calls. After AGENT_MAX_STEPS tool rounds
  the LLM is called once more without tools, so it has to answer.
* ERRORS: a failing tool becomes an "Error: ..." tool message, like ToolNode's
  handle_tool_errors, so the model can retry or say what failed.

Response shape matches POST /api/v1/agent/chat: answer, decisions, executions.
"""
import asyncio
import json
import logging
import time
from typing import Any

from openai import AsyncOpenAI

from app.core.config import settings
from app.graph.prompts import SYSTEM_PROMPT
from app.openai_agent import tools

logger = logging.getLogger(__name__)


def make_client() -> AsyncOpenAI:
    """Tests replace this with a scripted client."""
    return AsyncOpenAI(base_url=settings.llm_base_url, api_key=settings.llm_api_key or "unused")


def _content(result: Any) -> str:
    return result if isinstance(result, str) else json.dumps(result, default=str)


def _args(raw: str) -> Any:
    try:
        return json.loads(raw or "{}")
    except json.JSONDecodeError:
        return raw


async def run(message: str) -> dict[str, Any]:
    client = make_client()
    t0 = time.monotonic()
    ms = lambda: round((time.monotonic() - t0) * 1000)  # noqa: E731

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": message},
    ]
    decisions: list[dict[str, Any]] = []
    executions: list[dict[str, Any]] = []
    tool_defs = tools.chat_completions_tools()  # fixed for this request

    async def execute(call: Any) -> dict[str, Any]:
        run_ = {"tool": call.function.name, "args": _args(call.function.arguments),
                "status": "running", "error": None, "start_ms": ms(), "end_ms": None}
        executions.append(run_)
        try:
            content = _content(await tools.call_tool(call.function.name, call.function.arguments))
            run_["status"] = "ok"
        except Exception as exc:  # goes back to the model, does not fail the request
            content = f"Error: {type(exc).__name__}({exc})\n Please fix your mistakes."
            run_.update(status="error", error=str(exc))
        run_["end_ms"] = ms()
        return {"role": "tool", "tool_call_id": call.id, "content": content}

    for turn in range(1, settings.agent_max_steps + 2):
        last = turn > settings.agent_max_steps  # out of tool rounds: force an answer
        kwargs: dict[str, Any] = {}
        if tool_defs and not last:
            kwargs = {"tools": tool_defs, "parallel_tool_calls": settings.llm_parallel_tool_calls}
        resp = await client.chat.completions.create(
            model=settings.llm_model,
            messages=messages,
            temperature=settings.llm_temperature,
            **kwargs,
        )
        msg = resp.choices[0].message
        calls = msg.tool_calls or []
        logger.info("openai agent turn %d: %s", turn, [c.function.name for c in calls] or "final answer")
        decisions.append({
            "llm_turn": turn,
            "tool_calls": [{"tool": c.function.name, "args": _args(c.function.arguments)} for c in calls],
            "final_answer": not calls,
        })
        if not calls:
            return {"answer": msg.content or "", "decisions": decisions,
                    "executions": sorted(executions, key=lambda r: r["start_ms"])}

        messages.append({
            "role": "assistant",
            "content": msg.content,
            "tool_calls": [{"id": c.id, "type": "function",
                            "function": {"name": c.function.name, "arguments": c.function.arguments}}
                           for c in calls],
        })
        messages.extend(await asyncio.gather(*(execute(c) for c in calls)))

    raise RuntimeError("unreachable: the last turn is sent without tools")
