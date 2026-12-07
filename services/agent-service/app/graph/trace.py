"""Turn a run into a readable trace for the demo.

`decisions` is what the LLM asked for, turn by turn (from the AIMessages).
`ToolTraceHandler` is a LangChain callback handler, passed in the graph
config, that records what actually ran and when, so tool calls from the same
turn show up as overlapping.
"""
import time
from typing import Any, Optional
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, BaseMessage


def decisions(messages: list[BaseMessage]) -> list[dict[str, Any]]:
    out = []
    turn = 0
    for msg in messages:
        if isinstance(msg, AIMessage):
            turn += 1
            out.append({
                "llm_turn": turn,
                "tool_calls": [{"tool": c["name"], "args": c["args"]} for c in msg.tool_calls],
                "final_answer": not msg.tool_calls,
            })
    return out


class ToolTraceHandler(BaseCallbackHandler):
    # Run in the event loop, not a thread pool, so timestamps are taken at the
    # moment the tool starts and ends.
    run_inline = True

    def __init__(self) -> None:
        self.t0 = time.monotonic()
        self._runs: dict[UUID, dict[str, Any]] = {}

    def _ms(self) -> int:
        return round((time.monotonic() - self.t0) * 1000)

    def on_tool_start(self, serialized: dict[str, Any], input_str: str, *, run_id: UUID,
                      inputs: Optional[dict[str, Any]] = None, **kwargs: Any) -> None:
        name = (serialized or {}).get("name") or kwargs.get("name")
        args = inputs if inputs is not None else input_str
        self._runs[run_id] = {
            "tool": name,
            "args": args,
            "status": "running",
            "error": None,
            "start_ms": self._ms(),
            "end_ms": None,
        }
        print(f"[tool call ] {name}({args})")

    def on_tool_end(self, output: Any, *, run_id: UUID, **kwargs: Any) -> None:
        run = self._runs.get(run_id)
        if run:
            run.update(status="ok", end_ms=self._ms())
        name = run["tool"] if run else "?"
        print(f"[tool reply] {name} -> {output}")

    def on_tool_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        run = self._runs.get(run_id)
        if run:
            run.update(status="error", error=str(error), end_ms=self._ms())
        name = run["tool"] if run else "?"
        print(f"[tool error] {name} -> {error}")

    def executions(self) -> list[dict[str, Any]]:
        return sorted(self._runs.values(), key=lambda r: r["start_ms"])
