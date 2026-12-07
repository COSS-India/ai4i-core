"""An Agent is just a name + instructions + model + tool set (the same shape
every agent framework uses - OpenAI's Agent, LangGraph's create_react_agent -
as a plain dataclass instead of an SDK class), and running one is the same
five-step loop as before, written out by hand instead of via a framework
(no LangChain/LangGraph, no openai-agents SDK):

  1. Send the conversation plus the agent's tool schemas to the LLM.
  2. The LLM replies with text, or with one or more tool_calls.
  3. If there are no tool_calls, that reply is the final answer -> stop.
  4. Otherwise, run the matching Python function for each tool_call and
     append its result as a role="tool" message.
  5. Go back to step 1 so the LLM can see the tool results.

A safety cap (max_tool_turns) stops the loop if the model keeps calling
tools without ever answering.
"""
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx

from app.config import settings
from app.context import forwarded_headers
from app.tools import TOOL_SCHEMAS, TOOLS

logger = logging.getLogger(__name__)


@dataclass
class Agent:
    name: str
    tools: dict[str, Callable[..., Awaitable[Any]]]
    tool_schemas: list[dict]
    instructions: str = ""
    model: str = field(default_factory=lambda: settings.llm_model)


DEFAULT_AGENT = Agent(name="tool-call-agent", tools=TOOLS, tool_schemas=TOOL_SCHEMAS)


async def _call_llm(agent: Agent, messages: list[dict], *, turn: int) -> dict:
    """One /chat/completions round trip. Returns the assistant message."""
    logger.info(
        "[turn %d] STEP 1 -> LLM request | %d message(s) in history | tools offered: %s",
        turn, len(messages), [t["function"]["name"] for t in agent.tool_schemas],
    )
    logger.debug("[turn %d] full messages sent: %s", turn, json.dumps(messages, indent=2))

    headers = {"Authorization": f"Bearer {settings.llm_api_key}"} if settings.llm_api_key else {}
    async with httpx.AsyncClient(base_url=settings.llm_base_url, timeout=settings.http_timeout_seconds) as client:
        resp = await client.post(
            "/chat/completions",
            headers=headers,
            json={
                "model": agent.model,
                "temperature": settings.llm_temperature,
                "messages": messages,
                "tools": agent.tool_schemas,
            },
        )
        resp.raise_for_status()
        message = resp.json()["choices"][0]["message"]

    calls = message.get("tool_calls")
    if calls:
        logger.info(
            "[turn %d] STEP 2 <- LLM response | wants tool_call(s): %s",
            turn, [(c["function"]["name"], c["function"]["arguments"]) for c in calls],
        )
    else:
        logger.info(
            "[turn %d] STEP 2 <- LLM response | final content: %r",
            turn, message.get("content"),
        )
    return message


async def _run_tool_call(agent: Agent, call: dict, *, turn: int) -> dict:
    """Execute one tool_call and shape its result as a role="tool" message."""
    name = call["function"]["name"]
    args = json.loads(call["function"]["arguments"] or "{}")
    logger.info("[turn %d] STEP 4 -> executing function: %s(%s)", turn, name, args)

    fn = agent.tools.get(name)
    if fn is None:
        result: Any = {"error": f"unknown tool: {name}"}
    else:
        try:
            result = await fn(**args)
        except Exception as exc:  # noqa: BLE001 - surface the failure to the LLM instead of crashing the loop
            result = {"error": str(exc)}

    logger.info("[turn %d] STEP 4 <- function result: %s", turn, result)
    return {"role": "tool", "tool_call_id": call["id"], "content": json.dumps(result)}


async def run(agent: Agent, user_message: str, headers: dict[str, str]) -> str:
    """Answer one user message with `agent`, calling its tools as the LLM asks for them."""
    token = forwarded_headers.set(headers)
    try:
        logger.info("=== new request for agent %r: %r ===", agent.name, user_message)
        messages: list[dict] = []
        if agent.instructions:
            messages.append({"role": "system", "content": agent.instructions})
        messages.append({"role": "user", "content": user_message})
        for turn in range(1, settings.max_tool_turns + 1):
            message = await _call_llm(agent, messages, turn=turn)
            messages.append(message)
            calls = message.get("tool_calls")
            if not calls:
                logger.info("[turn %d] STEP 3: no tool_calls -> returning final answer (stopped after %d turn(s))", turn, turn)
                return message.get("content") or ""
            logger.info("[turn %d] STEP 3: tool_calls present -> continuing to STEP 4", turn)
            for call in calls:
                messages.append(await _run_tool_call(agent, call, turn=turn))
            logger.info("[turn %d] STEP 5: tool result(s) added to history -> looping back to STEP 1", turn)
        logger.warning("max_tool_turns (%d) reached without a final answer", settings.max_tool_turns)
        return "Stopped: the model kept calling tools without answering."
    finally:
        forwarded_headers.reset(token)
