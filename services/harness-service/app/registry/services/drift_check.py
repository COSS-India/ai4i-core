"""Scheduled drift check (design §5.4): every TOOL_DRIFT_CHECK_INTERVAL_S,
each active tool server is re-discovered through ``tool_service.refresh_server``
under a system actor, as a manual refresh: a changed tool gets a new draft
version (or its draft is updated), a removed one is marked removed and one
listed again is restored. A server that lists no tools at all is skipped
(DISCOVERY_EMPTY) rather than having every tool removed.

A tick runs on every harness pod; only the pod that wins the lock
(SET NX PX, never released — it expires shortly before the next tick) runs
the check. Each server gets its own session: a server whose discovery fails
(gateway unreachable, upstream error, name collision) is logged and skipped,
nothing is written for it, and the remaining servers are still checked.
"""

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, List
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.gateway.services.discovery import Discoverer
from ai4i_core.exceptions import AppError
from app.registry.models.tool import ToolServer
from app.registry.repositories.tool_repository import ToolRepository
from app.registry.services import tool_service
from app.registry.services.scope import CallerScope

logger = logging.getLogger(__name__)

SYSTEM_ACTOR = "system:tool-drift-check"
LOCK_KEY = "harness:lock:tool-drift-check"
#: The lock expires this long before the next tick, so the next tick is free.
LOCK_MARGIN_MS = 5000
LOCK_MIN_TTL_MS = 1000


@dataclass
class DriftCheckResult:
    checked: int = 0
    changed: int = 0
    failed: List[UUID] = field(default_factory=list)


def lock_ttl_ms(interval_s: int) -> int:
    return max(interval_s * 1000 - LOCK_MARGIN_MS, LOCK_MIN_TTL_MS)


def system_scope(server: ToolServer) -> CallerScope:
    """Writer scope for the server's own tenant; ADMIN so global servers
    pass ``ensure_writable``."""
    return CallerScope(tenant_id=server.tenant_id, is_admin=True, can_write=True, user_id=SYSTEM_ACTOR)


async def run_check(
    session_factory: Callable[[], AsyncSession], discoverer: Discoverer
) -> DriftCheckResult:
    result = DriftCheckResult()
    async with session_factory() as session:
        servers = await ToolRepository(session).list_active_servers()
        scopes = [(s.id, system_scope(s)) for s in servers]

    for server_id, scope in scopes:
        async with session_factory() as session:
            try:
                data = await tool_service.refresh_server(session, scope, server_id, discoverer, trust_empty=False)
            except asyncio.CancelledError:
                raise
            except AppError as exc:
                await session.rollback()
                result.failed.append(server_id)
                logger.warning("Tool drift check skipped server %s: %s (%s)", server_id, exc.code, exc.message)
                continue
            except Exception:
                await session.rollback()
                result.failed.append(server_id)
                logger.exception("Tool drift check failed for server %s", server_id)
                continue
        result.checked += 1
        result.changed += len(data.changes)

    logger.info(
        "Tool drift check: %d server(s) checked, %d tool(s) added, changed or removed, %d server(s) failed",
        result.checked, result.changed, len(result.failed),
    )
    return result


async def _try_lock(redis, interval_s: int) -> bool:
    return bool(await redis.set(LOCK_KEY, str(uuid.uuid4()), nx=True, px=lock_ttl_ms(interval_s)))


async def run_forever(
    session_factory: Callable[[], AsyncSession], redis, discoverer: Discoverer
) -> None:
    """Background loop started in the app lifespan."""
    interval = settings.tool_drift_check_interval_s
    while True:
        started = time.monotonic()
        try:
            if await _try_lock(redis, interval):
                await run_check(session_factory, discoverer)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Tool drift check tick failed")
        await asyncio.sleep(max(0.0, interval - (time.monotonic() - started)))
