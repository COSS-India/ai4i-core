"""Request/response bodies for the runs and threads API (design §6.2)."""

import uuid
from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class InputMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., max_length=200_000)


class RunInput(BaseModel):
    messages: list[InputMessage] = Field(..., min_length=1)


class CreateRunRequest(BaseModel):
    agent_id: uuid.UUID
    version: Optional[int] = Field(None, ge=1)
    thread_id: Optional[uuid.UUID] = None
    input: RunInput
    idempotency_key: Optional[str] = Field(None, min_length=1, max_length=255)
    stream: bool = False


class RunCreated(BaseModel):
    run_id: uuid.UUID
    thread_id: uuid.UUID
    status: str


class RunTotals(BaseModel):
    input_tokens: int
    output_tokens: int
    tool_calls: int
    steps: int


class RunResponse(BaseModel):
    run_id: uuid.UUID
    thread_id: uuid.UUID
    agent_id: uuid.UUID
    agent_version_id: uuid.UUID
    version: int
    status: str
    totals: RunTotals
    output: Any = None
    error: Optional[dict] = None
    trace_id: Optional[str] = None
    created_at: datetime
    started_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None

    @classmethod
    def from_row(cls, row) -> "RunResponse":
        return cls(
            run_id=row.id,
            thread_id=row.thread_id,
            agent_id=row.agent_id,
            agent_version_id=row.agent_version_id,
            version=row.agent_version,
            status=row.status,
            totals=RunTotals(
                input_tokens=row.input_tokens,
                output_tokens=row.output_tokens,
                tool_calls=row.tool_calls,
                steps=row.steps,
            ),
            output=row.output,
            error=row.error,
            trace_id=row.trace_id,
            created_at=row.created_at,
            started_at=row.started_at,
            ended_at=row.ended_at,
        )


class RunSummary(BaseModel):
    """A run in GET /runs: no input or output text."""

    run_id: uuid.UUID
    thread_id: uuid.UUID
    agent_id: uuid.UUID
    version: int
    status: str
    totals: RunTotals
    error_code: Optional[str] = None
    created_at: datetime
    ended_at: Optional[datetime] = None

    @classmethod
    def from_row(cls, row) -> "RunSummary":
        return cls(
            run_id=row.id,
            thread_id=row.thread_id,
            agent_id=row.agent_id,
            version=row.agent_version,
            status=row.status,
            totals=RunTotals(
                input_tokens=row.input_tokens,
                output_tokens=row.output_tokens,
                tool_calls=row.tool_calls,
                steps=row.steps,
            ),
            error_code=(row.error or {}).get("code"),
            created_at=row.created_at,
            ended_at=row.ended_at,
        )


class RunList(BaseModel):
    items: list[RunSummary]
    # Pass as ``cursor`` for the next (older) page; None on the last page.
    next_cursor: Optional[str] = None


class ThreadMessages(BaseModel):
    thread_id: uuid.UUID
    messages: list[dict]
