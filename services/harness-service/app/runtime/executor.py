"""Executes one run: lease, resolve, run token, graph (resume from checkpoint), finalize."""

import asyncio
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Optional

import redis.asyncio as aioredis
from jsonschema.exceptions import best_match
from langgraph.checkpoint.base import BaseCheckpointSaver
from opentelemetry import trace
from opentelemetry.trace import NonRecordingSpan, SpanContext, Status, StatusCode, TraceFlags
from referencing.exceptions import Unresolvable
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

from app.agent.context import RunContext
from app.agent.graph import build_graph
from app.agent.guards import Guard, GuardState, check_agent, unavailable_tools_message
from app.agent.messages import close_dangling_tool_calls, input_to_messages, last_assistant_text
from app.clients import Clients, HTTPFailure
from app.core import errors, semconv
from app.core.config import Settings
from app.core.json_schema import describe, schema_errors
from app.core.errors import LeaseLost, RunCancelled, RunTerminated, TransientError
from app.models import ACTIVE_STATUSES
from app.repositories.runs import RunStore, Totals

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(semconv.TRACER_NAME)

_RENEW_LEASE = """
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('pexpire', KEYS[1], ARGV[2])
end
return 0
"""
_RELEASE_LEASE = """
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('del', KEYS[1])
end
return 0
"""


def heartbeat_key(run_id) -> str:
    return f"agent-runtime:run:{run_id}:heartbeat"


def langgraph_thread_id(tenant_id: int, thread_id) -> str:
    return f"t{tenant_id}:{thread_id}"


def build_output(spec: dict, text: str):
    """Final output; with spec.output.json_schema the text must be JSON matching it."""
    schema = ((spec or {}).get("output") or {}).get("json_schema")
    if not schema:
        return text
    try:
        value = json.loads(text)
    except (ValueError, RecursionError) as exc:  # RecursionError: nested too deeply to parse
        raise RunTerminated("failed", errors.OUTPUT_SCHEMA, "Final output is not valid JSON.") from exc
    try:
        error = best_match(schema_errors(schema, value))
    except Unresolvable as exc:
        raise RunTerminated("failed", errors.OUTPUT_SCHEMA, "json_schema has an unresolvable $ref.") from exc
    if error is not None:
        raise RunTerminated("failed", errors.OUTPUT_SCHEMA, f"Final output does not match json_schema: {describe(error)}")
    return value


class RunExecutor:
    def __init__(
        self,
        settings: Settings,
        store: RunStore,
        clients: Clients,
        redis: aioredis.Redis,
        checkpointer: BaseCheckpointSaver,
    ):
        self.settings = settings
        self.store = store
        self.clients = clients
        self.redis = redis
        self.checkpointer = checkpointer
        self.graph = build_graph(checkpointer)

    # ── lease (the per-run heartbeat key) ─────────────────────────────────
    async def _acquire(self, run_id, owner: str) -> bool:
        ttl_ms = int(self.settings.heartbeat_stale_s * 1000)
        return bool(await self.redis.set(heartbeat_key(run_id), owner, nx=True, px=ttl_ms))

    async def _renew(self, run_id, owner: str) -> bool:
        ttl_ms = int(self.settings.heartbeat_stale_s * 1000)
        return bool(await self.redis.eval(_RENEW_LEASE, 1, heartbeat_key(run_id), owner, ttl_ms))

    async def _release(self, run_id, owner: str) -> None:
        await self.redis.eval(_RELEASE_LEASE, 1, heartbeat_key(run_id), owner)

    async def _heartbeat_loop(self, state: GuardState, owner: str, on_beat: Optional[Callable[[], Awaitable]]):
        while True:
            await asyncio.sleep(self.settings.heartbeat_interval_s)
            try:
                if not await self._renew(state.run_id, owner):
                    state.lease_lost = True
                    return
                await self.store.heartbeat(state.run_id)
                if on_beat is not None:
                    await on_beat()
            except Exception as exc:  # noqa: BLE001 - a missed beat is retried next interval
                logger.warning("Heartbeat failed for run %s: %s", state.run_id, type(exc).__name__)

    # ── tracing ───────────────────────────────────────────────────────────
    def _start_root_span(self, row, agent_name: str, agent_id: str, version: int):
        parent = None
        resumed = row.trace_id is not None and row.root_span_id is not None
        if resumed:
            # A resumed run continues the trace of its first attempt.
            parent = trace.set_span_in_context(
                NonRecordingSpan(
                    SpanContext(
                        trace_id=int(row.trace_id, 16),
                        span_id=int(row.root_span_id, 16),
                        is_remote=True,
                        trace_flags=TraceFlags(TraceFlags.SAMPLED),
                    )
                )
            )
        span = tracer.start_span(semconv.SPAN_INVOKE_AGENT.format(agent_name=agent_name), context=parent)
        ctx = span.get_span_context()
        trace_id = row.trace_id or f"{ctx.trace_id:032x}"
        span.set_attribute(semconv.ATTR_OPERATION_NAME, semconv.OP_INVOKE_AGENT)
        span.set_attribute(semconv.ATTR_AGENT_INVOCATION_ROOT, not resumed)
        span.set_attribute(semconv.ATTR_RUN_RESUMED, resumed)
        span.set_attribute(semconv.ATTR_RUN_ID, str(row.id))
        span.set_attribute(semconv.ATTR_TENANT_ID, row.tenant_id)
        span.set_attribute(semconv.ATTR_PLATFORM_TENANT_ID, str(row.tenant_id))
        if row.application_id is not None:
            span.set_attribute(semconv.ATTR_PLATFORM_APP_ID, str(row.application_id))
        span.set_attribute(semconv.ATTR_AGENT_ID, agent_id)
        span.set_attribute(semconv.ATTR_AGENT_NAME, agent_name)
        span.set_attribute(semconv.ATTR_AGENT_VERSION, str(version))
        span.set_attribute(semconv.ATTR_CORRELATION_ID, trace_id)
        return span, trace_id, f"{ctx.span_id:016x}"

    # ── run ───────────────────────────────────────────────────────────────
    async def _fail_before_start(self, run_id, status: str, code: str, message: str) -> None:
        await self.store.finalize(
            run_id, status=status, error={"code": code, "message": message}, output=None, totals=None,
            from_statuses=ACTIVE_STATUSES,
        )

    async def process(self, run_id: uuid.UUID, on_beat: Optional[Callable[[], Awaitable]] = None) -> None:
        """Run (or resume) one run. TransientError propagates: the caller leaves it for redelivery."""
        owner = uuid.uuid4().hex
        if not await self._acquire(run_id, owner):
            logger.info("Run %s is held by a live worker; skipping", run_id)
            return
        try:
            await self._process(run_id, owner, on_beat)
        except (OperationalError, InterfaceError, OSError) as exc:
            # The store was unreachable before the run recorded an outcome: ack'ing would
            # strand it in queued. Other database errors would fail the same way again.
            raise TransientError(f"run store unavailable: {type(exc).__name__}") from exc
        except DBAPIError as exc:
            if not exc.connection_invalidated:
                raise
            raise TransientError(f"run store connection lost: {type(exc).__name__}") from exc
        finally:
            await self._release(run_id, owner)

    async def _process(self, run_id: uuid.UUID, owner: str, on_beat) -> None:
        row = await self.store.get_run(run_id)
        if row is None or row.status not in ACTIVE_STATUSES:
            return
        limits = row.limits
        now = datetime.now(timezone.utc)
        if now >= (row.started_at or row.created_at) + timedelta(seconds=limits["max_wall_clock_s"]):
            await self._fail_before_start(run_id, "expired", errors.RUN_EXPIRED, "Run exceeded max_wall_clock_s.")
            return

        agent = await self.clients.resolve_agent(str(row.agent_id), row.tenant_id, row.agent_version)
        try:
            check_agent(agent)
        except RunTerminated as exc:
            await self._fail_before_start(run_id, exc.status, exc.code, exc.message)
            return
        if agent.unavailable_tools:
            await self._fail_before_start(
                run_id, "failed", errors.AGENT_TOOL_UNAVAILABLE, unavailable_tools_message(agent)
            )
            return
        if agent.agent_version_id != str(row.agent_version_id):
            await self._fail_before_start(
                run_id, "failed", errors.AGENT_VERSION_NOT_PUBLISHED, "Agent version no longer resolves."
            )
            return

        span, trace_id, root_span_id = self._start_root_span(row, agent.name, agent.agent_id, agent.version)
        root_context = trace.set_span_in_context(span)
        heartbeat: Optional[asyncio.Task] = None
        final_status = "running"
        try:
            row, first_start = await self.store.start(
                run_id,
                trace_id,
                root_span_id,
                {
                    "run_id": str(run_id),
                    "thread_id": str(row.thread_id),
                    "agent_id": agent.agent_id,
                    "version": agent.version,
                },
            )
            if row is None:
                return
            deadline = row.started_at + timedelta(seconds=limits["max_wall_clock_s"])
            state = GuardState(
                run_id=run_id,
                tenant_id=row.tenant_id,
                agent=agent,
                limits=limits,
                deadline=deadline,
                totals=Totals(row.input_tokens, row.output_tokens, row.tool_calls, row.steps),
            )
            guard = Guard(state, self.store, self.clients, self.settings.agent_status_refresh_s)
            state.agent_checked_at = guard.clock()
            heartbeat = asyncio.create_task(self._heartbeat_loop(state, owner, on_beat))
            final_status = await self._execute(row, first_start, agent, state, guard, root_context, trace_id)
            if final_status not in ("running", "cancelled"):  # cancel_run revokes the token itself
                await self._revoke_token(run_id)
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)
            span.set_attribute(semconv.ATTR_RUN_STATUS, final_status)
            if final_status not in ("completed", "running"):
                span.set_status(Status(StatusCode.ERROR))
            span.end()

    async def _revoke_token(self, run_id: uuid.UUID) -> None:
        """The run is over: its token stops working now rather than at its expiry."""
        try:
            await self.clients.revoke_run(str(run_id))
        except Exception as exc:  # noqa: BLE001 - the token still expires on its own
            logger.warning("Run %s: token revoke failed: %s", run_id, type(exc).__name__)

    async def _mint_token(self, row, agent, deadline: datetime) -> str:
        ttl = int((deadline - datetime.now(timezone.utc)).total_seconds()) + self.settings.run_token_ttl_grace_s
        try:
            return await self.clients.mint_run_token(
                {
                    "tenant_id": row.tenant_id,
                    "user_id": str(row.user_id) if row.user_id else None,
                    "application_id": row.application_id,
                    "api_key_id": row.api_key_id,
                    "tier_id": row.tier_id,
                    "agent_id": agent.agent_id,
                    "agent_name": agent.name,
                    "agent_version_id": agent.agent_version_id,
                    "run_id": str(row.id),
                    "run_created_at": row.created_at.isoformat(),
                    "ttl_seconds": max(ttl, 1),
                }
            )
        except HTTPFailure as failure:
            if failure.status_code == 401:
                raise RunTerminated(
                    "failed", errors.USER_SESSION_REVOKED, "The user who started the run was signed out."
                ) from failure
            raise RunTerminated("failed", errors.UPSTREAM_ERROR, f"Run token mint failed: {failure}") from failure

    async def _run_graph(self, row, token: str, guard: Guard, root_context, trace_id) -> dict:
        """Run the graph to its end, from the run's checkpoint if it has one. Returns the final state."""
        run_id = row.id
        config = {
            "configurable": {"thread_id": langgraph_thread_id(row.tenant_id, row.thread_id)},
            "metadata": {"run_id": str(run_id)},
        }
        latest = await self.checkpointer.aget_tuple(config)
        resuming = latest is not None and (latest.metadata or {}).get("run_id") == str(run_id)
        context = RunContext(
            run_id=run_id,
            token=token,
            store=self.store,
            clients=self.clients,
            guard=guard,
            root_context=root_context,
            trace_id=trace_id,
            input_pending=not resuming,
        )
        if resuming:
            snapshot = await self.graph.aget_state(config)
            if not snapshot.next:
                return snapshot.values
            graph_input = None
        else:
            # Committed history only: new input discards an unfinished turn's pending writes.
            history = (latest.checkpoint["channel_values"].get("messages") or []) if latest else []
            graph_input = {
                "messages": close_dangling_tool_calls(
                    history, "ERROR RUN_ENDED: the run ended before this tool call was executed."
                )
                + input_to_messages(row.input["messages"])
            }
        return await self.graph.ainvoke(graph_input, config, context=context, durability="sync")

    async def _execute(self, row, first_start, agent, state: GuardState, guard: Guard, root_context, trace_id) -> str:
        run_id = row.id
        try:
            token = await self._mint_token(row, agent, state.deadline)
            if not first_start:
                await self.store.abandon_llm_steps(run_id)
            state.call_counts = await self.store.executed_call_counts(run_id)

            result = await self._run_graph(row, token, guard, root_context, trace_id)
            output = build_output(agent.spec, last_assistant_text(result["messages"]))
            await self.store.finalize(run_id, status="completed", error=None, output=output, totals=state.totals)
            return "completed"
        except RunTerminated as exc:
            logger.info("Run %s ended %s: %s", run_id, exc.status, exc.code)
            await self.store.finalize(
                run_id, status=exc.status, error={"code": exc.code, "message": exc.message}, output=None,
                totals=state.totals,
            )
            return exc.status
        except RunCancelled:
            await self.store.save_totals(run_id, state.totals)
            return "cancelled"
        except LeaseLost:
            logger.warning("Run %s: lease lost; stopping without writes", run_id)
            return "running"
        except TransientError as exc:
            # Dependency down mid-start: leave the run for redelivery.
            logger.warning("Run %s: %s", run_id, exc)
            await self.store.save_totals(run_id, state.totals)
            raise
        except Exception:
            logger.exception("Run %s failed with an internal error", run_id)
            await self.store.finalize(
                run_id, status="failed", error={"code": errors.INTERNAL_ERROR, "message": "Internal error."},
                output=None, totals=state.totals,
            )
            return "failed"
