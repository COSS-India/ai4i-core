"""Conversion between LangChain messages (checkpoint state) and OpenAI chat format."""

import hashlib
import json
from typing import Any, Iterable

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage

_MAX_MODEL_CALL_ID = 64


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def args_hash(arguments: Any) -> str:
    return hashlib.sha256(canonical_json(arguments).encode("utf-8")).hexdigest()


def input_to_messages(items: Iterable[dict]) -> list[AnyMessage]:
    out: list[AnyMessage] = []
    for item in items:
        if item["role"] == "user":
            out.append(HumanMessage(content=item["content"]))
        else:
            out.append(AIMessage(content=item["content"]))
    return out


def to_openai(messages: Iterable[AnyMessage], instructions: str) -> list[dict]:
    out: list[dict] = []
    if instructions:
        out.append({"role": "system", "content": instructions})
    for m in messages:
        if isinstance(m, SystemMessage):
            out.append({"role": "system", "content": m.content})
        elif isinstance(m, HumanMessage):
            out.append({"role": "user", "content": m.content})
        elif isinstance(m, ToolMessage):
            out.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content})
        elif isinstance(m, AIMessage):
            entry: dict = {"role": "assistant", "content": m.content or None}
            calls = [
                {"id": c["id"], "type": "function",
                 "function": {"name": c["name"], "arguments": canonical_json(c["args"])}}
                for c in m.tool_calls
            ] + [
                {"id": c["id"], "type": "function",
                 "function": {"name": c["name"], "arguments": c.get("args") or ""}}
                for c in m.invalid_tool_calls
            ]
            if calls:
                entry["tool_calls"] = calls
            out.append(entry)
    return out


def _parse_arguments(arguments: Any) -> dict | None:
    """Tool call arguments as a dict; None when they are not a JSON object."""
    if isinstance(arguments, dict):
        return arguments
    try:
        parsed = json.loads(arguments) if arguments else {}
    except (TypeError, ValueError, RecursionError):  # RecursionError: nested too deeply to parse
        return None
    return parsed if isinstance(parsed, dict) else None


def from_openai_assistant(message: dict, id_prefix: str) -> AIMessage:
    """Build the checkpointed AIMessage.

    Tool call ids are prefixed with the LLM step (``s{seq}_``): models may
    reuse ids such as ``call_0`` across turns, and run_steps looks calls up by
    id when a run resumes. A missing or over-long model id becomes ``call{index}``
    (run_steps.tool_call_id is 128 characters); an id repeated within the message
    gets ``#{index}``, so two calls never share one step.
    """
    tool_calls = []
    invalid = []
    seen: set[str] = set()
    for index, raw in enumerate(message.get("tool_calls") or []):
        fn = raw.get("function") or {}
        raw_id = raw.get("id")
        if not isinstance(raw_id, str) or not raw_id or len(raw_id) > _MAX_MODEL_CALL_ID:
            raw_id = f"call{index}"
        base, suffix = raw_id, index
        while raw_id in seen:  # the renamed id can be one the model used too
            raw_id = f"{base[: _MAX_MODEL_CALL_ID - 8]}#{suffix}"
            suffix += 1
        seen.add(raw_id)
        call_id = f"{id_prefix}{raw_id}"
        name = fn.get("name") or ""
        arguments = fn.get("arguments")
        parsed = _parse_arguments(arguments)
        if parsed is not None:
            tool_calls.append({"id": call_id, "name": name, "args": parsed, "type": "tool_call"})
        else:
            invalid.append({"id": call_id, "name": name, "args": arguments if isinstance(arguments, str) else "",
                            "error": "arguments are not a JSON object", "type": "invalid_tool_call"})
    return AIMessage(content=message.get("content") or "", tool_calls=tool_calls, invalid_tool_calls=invalid)


def last_assistant_text(messages: list[AnyMessage]) -> str:
    for m in reversed(messages):
        if isinstance(m, AIMessage):
            return m.content if isinstance(m.content, str) else canonical_json(m.content)
    return ""


def close_dangling_tool_calls(history: list[AnyMessage], note: str) -> list[ToolMessage]:
    """Tool results for calls left unanswered by an earlier run that ended mid-turn.

    Chat APIs reject an assistant tool_calls message that is not followed by a
    result for every call, so a new run on the thread first answers them.
    """
    answered = {m.tool_call_id for m in history if isinstance(m, ToolMessage)}
    out = []
    for m in history:
        if isinstance(m, AIMessage):
            for c in [*m.tool_calls, *m.invalid_tool_calls]:
                if c["id"] not in answered:
                    out.append(ToolMessage(content=note, tool_call_id=c["id"], name=c["name"]))
    return out
