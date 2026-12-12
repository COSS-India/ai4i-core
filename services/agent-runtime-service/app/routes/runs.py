"""Runs API (design §6.2)."""

import base64
import binascii
import logging
import uuid
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import JSONResponse, StreamingResponse

from app.core import errors
from app.core.errors import Conflict, InvalidParameter, NotFound, TransientError, UpstreamUnavailable
from app.core.identity import get_identity
from app.dependencies import Runtime, get_runtime
from app.repositories.runs import Identity
from app.runtime.limits import effective_limits
from app.runtime.sse import stream_events
from app.runtime.worker import enqueue
from app.schemas import CreateRunRequest, RunCreated, RunList, RunResponse, RunSummary

logger = logging.getLogger(__name__)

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


def _encode_cursor(created_at: datetime, run_id: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(f"{created_at.isoformat()}|{run_id}".encode()).decode()


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        created_at, run_id = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
        parsed = datetime.fromisoformat(created_at)
        if parsed.tzinfo is None:
            raise ValueError("naive timestamp")
        return parsed, uuid.UUID(run_id)
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise InvalidParameter("cursor is not a value returned as next_cursor.", errors.INVALID_CURSOR) from exc


@router.get("", response_model=RunList)
async def list_runs(
    agent_id: Optional[uuid.UUID] = None,
    thread_id: Optional[uuid.UUID] = None,
    status: Optional[Literal["queued", "running", "completed", "failed", "cancelled", "expired"]] = None,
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
        before=_decode_cursor(cursor) if cursor else None,
        limit=limit + 1,
    )
    page = rows[:limit]
    next_cursor = _encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None
    return RunList(items=[RunSummary.from_row(r) for r in page], next_cursor=next_cursor)


@router.post("", status_code=202, response_model=RunCreated)
async def create_run(
    body: CreateRunRequest,
    identity: Identity = Depends(get_identity),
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

    try:
        agent = await rt.clients.resolve_agent(str(body.agent_id), identity.tenant_id, body.version)
    except TransientError as exc:
        raise UpstreamUnavailable("Agent registry is unavailable.") from exc
    if agent is None:
        if body.version is not None:
            raise NotFound("Published agent version", errors.AGENT_VERSION_NOT_PUBLISHED)
        raise NotFound("Agent", errors.AGENT_NOT_FOUND)
    if agent.status != "active":
        raise Conflict(f"Agent status is {agent.status}.", errors.AGENT_SUSPENDED)

    if body.thread_id is not None:
        thread = await rt.store.get_thread(body.thread_id, identity)
        if thread is None:
            raise NotFound("Thread")
        if str(thread.agent_id) != agent.agent_id:
            raise Conflict("Thread belongs to a different agent.", errors.THREAD_AGENT_MISMATCH)

    row, created = await rt.store.create_run(
        identity=identity,
        agent_id=uuid.UUID(agent.agent_id),
        agent_version_id=uuid.UUID(agent.agent_version_id),
        agent_version=agent.version,
        thread_id=body.thread_id,
        input_messages=[m.model_dump() for m in body.input.messages],
        limits=effective_limits(agent.spec),
        idempotency_key=body.idempotency_key,
    )
    if created:
        try:
            await enqueue(rt.redis, rt.settings.run_stream, row.id)
        except Exception as exc:
            logger.error("Enqueue failed for run %s: %s", row.id, type(exc).__name__)
            await rt.store.fail_unqueued(row.id, "Run queue unavailable.")
            raise UpstreamUnavailable("Run queue is unavailable.") from exc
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
    row = await rt.store.cancel(run_id, identity)
    if row is None:
        existing = await rt.store.get_run(run_id, identity)
        if existing is None:
            raise NotFound("Run")
        raise Conflict(f"Run is already {existing.status}.", errors.RUN_NOT_ACTIVE)
    try:
        await rt.clients.revoke_run(str(run_id))
    except Exception as exc:  # noqa: BLE001 - the worker still stops at its next guard check
        logger.warning("Run token revoke failed for run %s: %s", run_id, type(exc).__name__)
    return _created(row)
