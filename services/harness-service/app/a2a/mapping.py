"""Runs and run events as A2A tasks and task events."""

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from a2a.types import (
    Artifact,
    Message,
    Part,
    Role,
    Task,
    TaskArtifactUpdateEvent,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
)
from a2a.utils.errors import ContentTypeNotSupportedError, InvalidParamsError
from google.protobuf import json_format
from google.protobuf.struct_pb2 import Struct, Value
from google.protobuf.timestamp_pb2 import Timestamp

ANSWER_ARTIFACT = "answer"

_STATE = {
    "queued": TaskState.TASK_STATE_SUBMITTED,
    "running": TaskState.TASK_STATE_WORKING,
    "completed": TaskState.TASK_STATE_COMPLETED,
    "failed": TaskState.TASK_STATE_FAILED,
    "expired": TaskState.TASK_STATE_FAILED,
    "cancelled": TaskState.TASK_STATE_CANCELED,
}


def task_state(run_status: str) -> int:
    return _STATE[run_status]


def _struct(values: dict) -> Struct:
    s = Struct()
    s.update(values)
    return s


def _timestamp(dt: datetime) -> Timestamp:
    ts = Timestamp()
    ts.FromDatetime(dt.astimezone(timezone.utc) if dt.tzinfo else dt)
    return ts


def _agent_message(row, text: str) -> Message:
    return Message(
        message_id=str(uuid.uuid4()),
        context_id=str(row.thread_id),
        task_id=str(row.id),
        role=Role.ROLE_AGENT,
        parts=[Part(text=text)],
    )


def _error_message(row) -> Optional[Message]:
    if row.status not in ("failed", "expired"):
        return None
    error = row.error or {}
    code, message = error.get("code"), error.get("message") or "The run failed."
    return _agent_message(row, f"{code}: {message}" if code else message)


def run_status(row) -> TaskStatus:
    status = TaskStatus(state=task_state(row.status))
    stamp = row.ended_at or row.started_at or row.created_at
    if stamp is not None:
        status.timestamp.CopyFrom(_timestamp(stamp))
    message = _error_message(row)
    if message is not None:
        status.message.CopyFrom(message)
    return status


def answer_artifact(output: Any) -> Artifact:
    if isinstance(output, str):
        part = Part(text=output)
    else:
        part = Part(data=json_format.ParseDict(output, Value()))
    return Artifact(artifact_id=ANSWER_ARTIFACT, name=ANSWER_ARTIFACT, parts=[part])


def _metadata(row) -> Struct:
    return _struct(
        {
            "agent_version": row.agent_version,
            "steps": row.steps,
            "tool_calls": row.tool_calls,
            "input_tokens": row.input_tokens,
            "output_tokens": row.output_tokens,
        }
    )


def run_task(row, history: tuple[Message, ...] = (), with_artifacts: bool = True) -> Task:
    task = Task(
        id=str(row.id),
        context_id=str(row.thread_id),
        status=run_status(row),
        history=list(history),
        metadata=_metadata(row),
    )
    if with_artifacts and row.status == "completed" and row.output is not None:
        task.artifacts.append(answer_artifact(row.output))
    return task


def status_event(row, status: Optional[TaskStatus] = None, metadata: Optional[dict] = None) -> TaskStatusUpdateEvent:
    event = TaskStatusUpdateEvent(
        task_id=str(row.id),
        context_id=str(row.thread_id),
        status=status if status is not None else run_status(row),
    )
    if metadata:
        event.metadata.CopyFrom(_struct(metadata))
    return event


def working_event(row, metadata: Optional[dict] = None) -> TaskStatusUpdateEvent:
    status = TaskStatus(state=TaskState.TASK_STATE_WORKING)
    status.timestamp.CopyFrom(_timestamp(datetime.now(timezone.utc)))
    return status_event(row, status, metadata)


def artifact_event(row) -> TaskArtifactUpdateEvent:
    return TaskArtifactUpdateEvent(
        task_id=str(row.id),
        context_id=str(row.thread_id),
        artifact=answer_artifact(row.output),
        last_chunk=True,
    )


def input_text(message: Message) -> str:
    """The user text of an A2A message: text parts, and data parts as compact JSON."""
    texts: list[str] = []
    for part in message.parts:
        kind = part.WhichOneof("content")
        if kind == "text":
            texts.append(part.text)
        elif kind == "data":
            texts.append(json.dumps(json_format.MessageToDict(part.data), separators=(",", ":"), ensure_ascii=False))
        else:
            raise ContentTypeNotSupportedError(f"Message parts of type {kind!r} are not supported; send text or data.")
    text = "\n".join(t for t in texts if t)
    if not text.strip():
        raise InvalidParamsError("The message has no text or data.")
    return text
