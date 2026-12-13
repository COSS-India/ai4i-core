"""Start and cancel runs: shared by the runs API and the A2A endpoint."""

import logging
import uuid
from typing import Optional

from app.core import errors
from app.core.errors import Conflict, NotFound, TransientError, UpstreamUnavailable
from app.dependencies import Runtime
from app.repositories.runs import Identity
from app.runtime.limits import effective_limits
from app.runtime.worker import enqueue

logger = logging.getLogger(__name__)


async def start_run(
    rt: Runtime,
    identity: Identity,
    *,
    agent_id: uuid.UUID,
    version: Optional[int],
    thread_id: Optional[uuid.UUID],
    input_messages: list[dict],
    idempotency_key: Optional[str] = None,
):
    """Create and enqueue a run of a published, active agent version. Returns the run row."""
    try:
        agent = await rt.clients.resolve_agent(str(agent_id), identity.tenant_id, version)
    except TransientError as exc:
        raise UpstreamUnavailable("Agent registry is unavailable.") from exc
    if agent is None:
        if version is not None:
            raise NotFound("Published agent version", errors.AGENT_VERSION_NOT_PUBLISHED)
        raise NotFound("Agent", errors.AGENT_NOT_FOUND)
    if agent.status != "active":
        raise Conflict(f"Agent status is {agent.status}.", errors.AGENT_SUSPENDED)

    if thread_id is not None:
        thread = await rt.store.get_thread(thread_id, identity)
        if thread is None:
            raise NotFound("Thread")
        if str(thread.agent_id) != agent.agent_id:
            raise Conflict("Thread belongs to a different agent.", errors.THREAD_AGENT_MISMATCH)

    row, created = await rt.store.create_run(
        identity=identity,
        agent_id=uuid.UUID(agent.agent_id),
        agent_version_id=uuid.UUID(agent.agent_version_id),
        agent_version=agent.version,
        thread_id=thread_id,
        input_messages=input_messages,
        limits=effective_limits(agent.spec),
        idempotency_key=idempotency_key,
    )
    if created:
        try:
            await enqueue(rt.redis, rt.settings.run_stream, row.id)
        except Exception as exc:
            logger.error("Enqueue failed for run %s: %s", row.id, type(exc).__name__)
            await rt.store.fail_unqueued(row.id, "Run queue unavailable.")
            raise UpstreamUnavailable("Run queue is unavailable.") from exc
    return row


async def cancel_run(rt: Runtime, identity: Identity, run_id: uuid.UUID):
    """Cancel an active run the caller may act on. Returns the cancelled run row."""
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
    return row
