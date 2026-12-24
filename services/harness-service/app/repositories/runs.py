"""Persistence for threads, runs, run_steps and run_events (schema agent_runtime).

Every SSE event row is written in the same transaction as the state change it
reports; seq numbers come from counters on the runs row, so the row lock
orders concurrent writers (API cancel vs worker).
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import redis.asyncio as aioredis
from sqlalchemy import and_, exists, false, func, insert, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.core.errors import SERVICE_UNAVAILABLE, THREAD_BUSY, Conflict, ThreadIdTaken
from app.models import ACTIVE_STATUSES, run_events, run_steps, runs, threads

RUN_CANCELLED_EVENT = "run.cancelled"
TERMINAL_EVENTS = ("run.completed", "run.failed", RUN_CANCELLED_EVENT)


def events_channel(run_id: Any) -> str:
    return f"agent-runtime:run-events:{run_id}"


@dataclass
class Identity:
    tenant_id: int
    user_id: Optional[uuid.UUID]
    application_id: Optional[int]
    api_key_id: Optional[int]
    tier_id: Optional[str]
    # Admin or tenant admin: sees every run and thread in the tenant.
    tenant_wide: bool = False


def visible_runs(identity: "Identity"):
    """Runs the caller may see or act on: the whole tenant for an admin or tenant
    admin; otherwise only the caller's own — an API-key caller's runs are those
    started with that key, a user's are those they started without a key (an
    API-key request's X-User-ID is the key's creator, not the caller)."""
    cond = runs.c.tenant_id == identity.tenant_id
    if identity.tenant_wide:
        return cond
    if identity.api_key_id is not None:
        return and_(cond, runs.c.api_key_id == identity.api_key_id)
    if identity.user_id is not None:
        return and_(cond, runs.c.user_id == identity.user_id, runs.c.api_key_id.is_(None))
    return false()


@dataclass
class Totals:
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: int = 0
    steps: int = 0

    def values(self) -> dict:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "tool_calls": self.tool_calls,
            "steps": self.steps,
        }


async def _emit(conn: AsyncConnection, run_id: uuid.UUID, type_: str, data: dict) -> int:
    seq = (
        await conn.execute(
            update(runs)
            .where(runs.c.id == run_id)
            .values(last_event_seq=runs.c.last_event_seq + 1)
            .returning(runs.c.last_event_seq)
        )
    ).scalar_one()
    await conn.execute(insert(run_events).values(run_id=run_id, seq=seq, type=type_, data=data))
    return seq


async def _emit_step(conn: AsyncConnection, run_id: uuid.UUID, type_: str, data: dict) -> Optional[int]:
    """A step event, only while the run is active: a step that finishes after the
    run was cancelled or ended is recorded in run_steps, but its event would follow
    the terminal event, which closes every stream. The seq update takes the run
    row lock, so this and a concurrent cancel/finalize are ordered."""
    seq = (
        await conn.execute(
            update(runs)
            .where(and_(runs.c.id == run_id, runs.c.status.in_(ACTIVE_STATUSES)))
            .values(last_event_seq=runs.c.last_event_seq + 1)
            .returning(runs.c.last_event_seq)
        )
    ).scalar_one_or_none()
    if seq is not None:
        await conn.execute(insert(run_events).values(run_id=run_id, seq=seq, type=type_, data=data))
    return seq


class RunStore:
    def __init__(self, engine: AsyncEngine, redis: aioredis.Redis):
        self.engine = engine
        self.redis = redis

    async def _publish(self, run_id: uuid.UUID) -> None:
        await self.redis.publish(events_channel(run_id), "1")

    # ── threads ───────────────────────────────────────────────────────────
    async def get_thread(self, thread_id: uuid.UUID, identity: "Identity"):
        """The thread when the caller may see it: it belongs to the tenant and holds
        at least one run visible to the caller (threads are owned through their runs)."""
        cond = and_(threads.c.id == thread_id, threads.c.tenant_id == identity.tenant_id)
        if not identity.tenant_wide:
            cond = and_(cond, exists().where(and_(runs.c.thread_id == threads.c.id, visible_runs(identity))))
        async with self.engine.connect() as conn:
            return (await conn.execute(select(threads).where(cond))).first()

    # ── runs: API side ────────────────────────────────────────────────────
    async def get_run(self, run_id: uuid.UUID, identity: Optional["Identity"] = None):
        """By id; with ``identity``, only when visible to that caller (API side).
        Workers call it without one."""
        cond = runs.c.id == run_id
        if identity is not None:
            cond = and_(cond, visible_runs(identity))
        async with self.engine.connect() as conn:
            return (await conn.execute(select(runs).where(cond))).first()

    async def list_runs(
        self,
        identity: "Identity",
        *,
        agent_id: Optional[uuid.UUID],
        thread_id: Optional[uuid.UUID],
        status: Optional[str],
        before: Optional[tuple[datetime, uuid.UUID]],
        limit: int,
        include_output: bool = False,
    ) -> list:
        """The runs visible to the caller, newest first (created_at, id), strictly
        before ``before`` when given. Summary columns only: no input, and output
        only when ``include_output``."""
        cond = [visible_runs(identity)]
        if agent_id is not None:
            cond.append(runs.c.agent_id == agent_id)
        if thread_id is not None:
            cond.append(runs.c.thread_id == thread_id)
        if status is not None:
            cond.append(runs.c.status == status)
        if before is not None:
            cond.append(tuple_(runs.c.created_at, runs.c.id) < tuple_(*before))
        columns = [
            runs.c.id, runs.c.thread_id, runs.c.agent_id, runs.c.agent_version, runs.c.status,
            runs.c.input_tokens, runs.c.output_tokens, runs.c.tool_calls, runs.c.steps,
            runs.c.error, runs.c.created_at, runs.c.started_at, runs.c.ended_at,
        ]
        if include_output:
            columns.append(runs.c.output)
        stmt = (
            select(*columns)
            .where(and_(*cond))
            .order_by(runs.c.created_at.desc(), runs.c.id.desc())
            .limit(limit)
        )
        async with self.engine.connect() as conn:
            return list((await conn.execute(stmt)).all())

    async def get_run_by_idempotency_key(self, tenant_id: int, key: str):
        async with self.engine.connect() as conn:
            return (
                await conn.execute(
                    select(runs).where(and_(runs.c.tenant_id == tenant_id, runs.c.idempotency_key == key))
                )
            ).first()

    async def create_run(
        self,
        *,
        identity: Identity,
        agent_id: uuid.UUID,
        agent_version_id: uuid.UUID,
        agent_version: int,
        thread_id: Optional[uuid.UUID],
        input_messages: list[dict],
        limits: dict,
        idempotency_key: Optional[str],
        new_thread: bool = False,
    ):
        """Insert the run as queued (and its thread when new). Returns (row, created).
        ``new_thread`` creates the thread with the given ``thread_id``; raises
        ThreadIdTaken when any thread, of any tenant, already has that id."""
        run_id = uuid.uuid4()
        try:
            async with self.engine.begin() as conn:
                if thread_id is None or new_thread:
                    thread_id = thread_id or uuid.uuid4()
                    await conn.execute(
                        insert(threads).values(
                            id=thread_id,
                            tenant_id=identity.tenant_id,
                            user_id=identity.user_id,
                            application_id=identity.application_id,
                            agent_id=agent_id,
                        )
                    )
                row = (
                    await conn.execute(
                        insert(runs)
                        .values(
                            id=run_id,
                            tenant_id=identity.tenant_id,
                            application_id=identity.application_id,
                            api_key_id=identity.api_key_id,
                            user_id=identity.user_id,
                            tier_id=identity.tier_id,
                            agent_id=agent_id,
                            agent_version_id=agent_version_id,
                            agent_version=agent_version,
                            thread_id=thread_id,
                            status="queued",
                            limits=limits,
                            input={"messages": input_messages},
                            idempotency_key=idempotency_key,
                        )
                        .returning(*runs.c)
                    )
                ).first()
            return row, True
        except IntegrityError as exc:
            text = str(exc.orig)
            if "threads_pkey" in text:
                raise ThreadIdTaken() from exc
            if "uq_runs_thread_active" in text:
                raise Conflict("Thread already has a queued or running run.", THREAD_BUSY) from exc
            if "uq_runs_tenant_idempotency_key" in text and idempotency_key:
                existing = await self.get_run_by_idempotency_key(identity.tenant_id, idempotency_key)
                if existing is not None:
                    return existing, False
            raise

    async def fail_unqueued(self, run_id: uuid.UUID, message: str) -> None:
        """The stream append failed after the insert; the run can never start."""
        await self.finalize(
            run_id,
            status="failed",
            error={"code": SERVICE_UNAVAILABLE, "message": message},
            output=None,
            totals=None,
            from_statuses=("queued",),
        )

    async def cancel(self, run_id: uuid.UUID, identity: "Identity"):
        async with self.engine.begin() as conn:
            row = (
                await conn.execute(
                    update(runs)
                    .where(
                        and_(
                            runs.c.id == run_id,
                            visible_runs(identity),
                            runs.c.status.in_(ACTIVE_STATUSES),
                        )
                    )
                    .values(status="cancelled", ended_at=func.now(), input=None)
                    .returning(*runs.c)
                )
            ).first()
            if row is not None:
                await _emit(conn, run_id, RUN_CANCELLED_EVENT, {"run_id": str(run_id)})
        if row is not None:
            await self._publish(run_id)
        return row

    async def list_events(self, run_id: uuid.UUID, after_seq: int, limit: int = 500):
        async with self.engine.connect() as conn:
            return (
                await conn.execute(
                    select(run_events.c.seq, run_events.c.type, run_events.c.data)
                    .where(and_(run_events.c.run_id == run_id, run_events.c.seq > after_seq))
                    .order_by(run_events.c.seq)
                    .limit(limit)
                )
            ).all()

    # ── runs: worker side ─────────────────────────────────────────────────
    async def run_status(self, run_id: uuid.UUID) -> str:
        async with self.engine.connect() as conn:
            return (await conn.execute(select(runs.c.status).where(runs.c.id == run_id))).scalar_one()

    async def start(self, run_id: uuid.UUID, trace_id: str, root_span_id: str, event_data: dict):
        """queued→running (first start, emits run.started) or running→running (resume).

        Returns (row, first_start); row is None when the run is no longer active.
        """
        async with self.engine.begin() as conn:
            current = (
                await conn.execute(select(runs.c.status).where(runs.c.id == run_id).with_for_update())
            ).scalar_one_or_none()
            if current not in ACTIVE_STATUSES:
                return None, False
            first = current == "queued"
            values: dict[str, Any] = {"status": "running", "heartbeat_at": func.now()}
            if first:
                values.update(started_at=func.now(), trace_id=trace_id, root_span_id=root_span_id)
            row = (
                await conn.execute(update(runs).where(runs.c.id == run_id).values(**values).returning(*runs.c))
            ).first()
            if first:
                await _emit(conn, run_id, "run.started", event_data)
        if first:
            await self._publish(run_id)
        return row, first

    async def heartbeat(self, run_id: uuid.UUID) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(
                update(runs)
                .where(and_(runs.c.id == run_id, runs.c.status == "running"))
                .values(heartbeat_at=func.now())
            )

    async def clear_input(self, run_id: uuid.UUID) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(update(runs).where(runs.c.id == run_id).values(input=None))

    async def claim_stale_running(self, stale_s: float) -> list[uuid.UUID]:
        """Bump heartbeat_at on running runs whose heartbeat is stale; the caller re-enqueues them."""
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=stale_s)
        async with self.engine.begin() as conn:
            rows = (
                await conn.execute(
                    update(runs)
                    .where(and_(runs.c.status == "running", runs.c.heartbeat_at < cutoff))
                    .values(heartbeat_at=func.now())
                    .returning(runs.c.id)
                )
            ).all()
        return [r.id for r in rows]

    async def queued_past_wall_clock(self) -> list[uuid.UUID]:
        """Queued runs older than their max_wall_clock_s. A worker would expire them on
        pickup; these were never picked up (their stream entry was lost)."""
        ends = runs.c.created_at + func.make_interval(0, 0, 0, 0, 0, 0, runs.c.limits["max_wall_clock_s"].as_float())
        async with self.engine.connect() as conn:
            rows = (await conn.execute(select(runs.c.id).where(and_(runs.c.status == "queued", ends < func.now())))).all()
        return [r.id for r in rows]

    async def finalize(
        self,
        run_id: uuid.UUID,
        *,
        status: str,
        error: Optional[dict],
        output: Any,
        totals: Optional[Totals],
        from_statuses: tuple[str, ...] = ("running",),
    ) -> bool:
        values: dict[str, Any] = {"status": status, "ended_at": func.now(), "error": error, "input": None}
        if output is not None:
            values["output"] = output
        if totals is not None:
            values.update(totals.values())
        event_type = {"completed": "run.completed", "cancelled": RUN_CANCELLED_EVENT}.get(status, "run.failed")
        async with self.engine.begin() as conn:
            row = (
                await conn.execute(
                    update(runs)
                    .where(and_(runs.c.id == run_id, runs.c.status.in_(from_statuses)))
                    .values(**values)
                    .returning(runs.c.id)
                )
            ).first()
            if row is None:
                return False
            data: dict[str, Any] = {"run_id": str(run_id), "status": status}
            if totals is not None:
                data["totals"] = totals.values()
            if error is not None:
                data["error"] = error
            if status == "completed":
                data["output"] = output
            await _emit(conn, run_id, event_type, data)
        await self._publish(run_id)
        return True

    async def save_totals(self, run_id: uuid.UUID, totals: Totals) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(update(runs).where(runs.c.id == run_id).values(**totals.values()))

    # ── run_steps ─────────────────────────────────────────────────────────
    async def start_step(
        self,
        run_id: uuid.UUID,
        type_: str,
        *,
        status: str = "started",
        totals: Optional[Totals] = None,
        event: Optional[tuple[str, dict]] = None,
        **fields: Any,
    ) -> int:
        values: dict[str, Any] = {"last_step_seq": runs.c.last_step_seq + 1}
        if totals is not None:
            values.update(totals.values())
        async with self.engine.begin() as conn:
            seq = (
                await conn.execute(
                    update(runs).where(runs.c.id == run_id).values(**values).returning(runs.c.last_step_seq)
                )
            ).scalar_one()
            await conn.execute(insert(run_steps).values(run_id=run_id, seq=seq, type=type_, status=status, **fields))
            if event is not None:
                await _emit_step(conn, run_id, event[0], event[1])
        if event is not None:
            await self._publish(run_id)
        return seq

    async def finish_step(
        self,
        run_id: uuid.UUID,
        seq: int,
        *,
        status: str,
        totals: Optional[Totals] = None,
        events: tuple[tuple[str, dict], ...] = (),
        **fields: Any,
    ) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(
                update(run_steps)
                .where(and_(run_steps.c.run_id == run_id, run_steps.c.seq == seq))
                .values(status=status, **fields)
            )
            if totals is not None:
                await conn.execute(update(runs).where(runs.c.id == run_id).values(**totals.values()))
            for type_, data in events:
                await _emit_step(conn, run_id, type_, data)
        if events:
            await self._publish(run_id)

    async def tool_steps_for_call(self, run_id: uuid.UUID, tool_call_id: str):
        async with self.engine.connect() as conn:
            return (
                await conn.execute(
                    select(run_steps)
                    .where(
                        and_(
                            run_steps.c.run_id == run_id,
                            run_steps.c.type == "tool",
                            run_steps.c.tool_call_id == tool_call_id,
                        )
                    )
                    .order_by(run_steps.c.seq)
                )
            ).all()

    async def close_unfinished_tool_steps(
        self,
        run_id: uuid.UUID,
        tool_call_id: str,
        status: str,
        error_code: Optional[str],
        event: Optional[tuple[str, dict]] = None,
    ) -> None:
        """Close tool steps a dead worker left `started` for this call."""
        async with self.engine.begin() as conn:
            await conn.execute(
                update(run_steps)
                .where(
                    and_(
                        run_steps.c.run_id == run_id,
                        run_steps.c.tool_call_id == tool_call_id,
                        run_steps.c.status == "started",
                    )
                )
                .values(status=status, error_code=error_code)
            )
            if event is not None:
                await _emit_step(conn, run_id, event[0], event[1])
        if event is not None:
            await self._publish(run_id)

    async def abandon_llm_steps(self, run_id: uuid.UUID) -> None:
        """LLM steps left `started` by a dead worker; the llm node re-runs from the checkpoint."""
        async with self.engine.begin() as conn:
            await conn.execute(
                update(run_steps)
                .where(and_(run_steps.c.run_id == run_id, run_steps.c.type == "llm", run_steps.c.status == "started"))
                .values(status="abandoned")
            )

    async def executed_call_counts(self, run_id: uuid.UUID) -> dict[tuple[str, str], int]:
        """Distinct executed tool calls per (exposed_name, args_hash), for the repeat guard."""
        async with self.engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(
                        run_steps.c.exposed_name,
                        run_steps.c.args_hash,
                        func.count(func.distinct(run_steps.c.tool_call_id)),
                    )
                    .where(
                        and_(
                            run_steps.c.run_id == run_id,
                            run_steps.c.type == "tool",
                            run_steps.c.status != "blocked",
                            run_steps.c.args_hash.is_not(None),
                        )
                    )
                    .group_by(run_steps.c.exposed_name, run_steps.c.args_hash)
                )
            ).all()
        return {(r[0], r[1]): int(r[2]) for r in rows}
