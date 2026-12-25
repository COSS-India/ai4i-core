"""Runs API (design §6.2)."""

import uuid
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import JSONResponse, StreamingResponse

from app.core import errors
from app.core.cursor import decode_cursor, encode_cursor
from app.core.errors import Conflict, NotFound
from app.core.identity import get_identity, get_run_identity
from app.dependencies import Runtime, get_runtime
from app.models import ACTIVE_STATUSES, TERMINAL_STATUSES
from app.repositories.runs import Identity
from app.runtime import run_ops
from app.runtime.sse import stream_events
from app.schemas import CreateRunRequest, RunCreated, RunList, RunResponse, RunSummary

RunStatus = Literal[ACTIVE_STATUSES + TERMINAL_STATUSES]

router = APIRouter(prefix="/runs", tags=["runs"])

# no-transform: a compressing proxy (gzip) would otherwise buffer the stream until it ends.
_SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}


def _sse(rt: Runtime, run_id: uuid.UUID, after_seq: int) -> StreamingResponse:
    return StreamingResponse(
        stream_events(rt.store, rt.redis, run_id, after_seq, rt.settings.sse_wait_s, rt.settings.sse_keepalive_s),
        media_type="text/event-stream",
        headers={**_SSE_HEADERS, "X-Run-ID": str(run_id)},
    )


def _created(row, status_code: int = 202) -> JSONResponse:
    body = RunCreated(run_id=row.id, thread_id=row.thread_id, status=row.status)
    return JSONResponse(status_code=status_code, content=body.model_dump(mode="json"))


@router.get("", response_model=RunList)
async def list_runs(
    agent_id: Optional[uuid.UUID] = None,
    thread_id: Optional[uuid.UUID] = None,
    status: Optional[RunStatus] = None,
    limit: int = Query(20, ge=1, le=100),
    cursor: Optional[str] = Query(None, max_length=200),
    identity: Identity = Depends(get_identity),
    rt: Runtime = Depends(get_runtime),
):
    """The caller's runs (the whole tenant for an admin or tenant admin), newest
    first. ``next_cursor`` pages to older runs."""
    rows = await rt.store.list_runs(
        identity,
        agent_id=agent_id,
        thread_id=thread_id,
        status=status,
        before=decode_cursor(cursor) if cursor else None,
        limit=limit + 1,
    )
    page = rows[:limit]
    next_cursor = encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None
    return RunList(items=[RunSummary.from_row(r) for r in page], next_cursor=next_cursor)


@router.post("", status_code=202, response_model=RunCreated)
async def create_run(
    body: CreateRunRequest,
    identity: Identity = Depends(get_run_identity),
    rt: Runtime = Depends(get_runtime),
):
    if body.idempotency_key:
        existing = await rt.store.get_run_by_idempotency_key(identity.tenant_id, body.idempotency_key)
        if existing is not None:
            # Keys are unique per tenant; another caller's key must neither return
            # their run nor reveal that it exists beyond the conflict itself.
            if await rt.store.get_run(existing.id, identity) is None:
                raise Conflict("Idempotency key is already in use.", errors.IDEMPOTENCY_KEY_CONFLICT)
            return _sse(rt, existing.id, 0) if body.stream else _created(existing)

    row = await run_ops.start_run(
        rt,
        identity,
        agent_id=body.agent_id,
        version=body.version,
        thread_id=body.thread_id,
        input_messages=[m.model_dump() for m in body.input.messages],
        idempotency_key=body.idempotency_key,
    )
    return _sse(rt, row.id, 0) if body.stream else _created(row)


@router.get("/{run_id}", response_model=RunResponse)
async def get_run(
    run_id: uuid.UUID,
    identity: Identity = Depends(get_identity),
    rt: Runtime = Depends(get_runtime),
):
    row = await rt.store.get_run(run_id, identity)
    if row is None:
        raise NotFound("Run")
    return RunResponse.from_row(row)


@router.get("/{run_id}/events")
async def run_events(
    run_id: uuid.UUID,
    identity: Identity = Depends(get_identity),
    rt: Runtime = Depends(get_runtime),
    last_event_id: Optional[str] = Header(None, alias="Last-Event-ID"),
):
    row = await rt.store.get_run(run_id, identity)
    if row is None:
        raise NotFound("Run")
    try:
        after = int(last_event_id) if last_event_id else 0
    except ValueError:
        after = 0
    return _sse(rt, run_id, after)


@router.post("/{run_id}/cancel", status_code=202, response_model=RunCreated)
async def cancel_run(
    run_id: uuid.UUID,
    identity: Identity = Depends(get_identity),
    rt: Runtime = Depends(get_runtime),
):
    row = await run_ops.cancel_run(rt, identity, run_id)
    return _created(row)
