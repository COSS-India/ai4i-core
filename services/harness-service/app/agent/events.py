"""Run events and tool replies the nodes produce."""

from typing import Any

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
