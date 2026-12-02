"""A service's published status and Tiers in Redis, read by inference-service.

    core:service_access:<service_id>   STRING   {"is_published": bool, "tier_ids": [str]}

inference-service caches each service's details in memory for CACHE_TTL_SECONDS
and reads this key on every request, so an unpublish or Tier change takes effect
on every pod at once instead of when that cache expires. The key has no TTL for
a live service. A deleted service keeps an unpublished marker for
DELETED_TTL_SECONDS, long enough to outlast any pod's cached copy.

Written after every service commit and rebuilt at startup. A write failure is
logged, not raised: the change is already committed, and inference-service
falls back to its cached copy when the key is missing or unreadable.
"""
import json
import logging
from typing import Iterable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model_management.service import Service

logger = logging.getLogger(__name__)

KEY_PREFIX = "core:service_access:"
DELETED_TTL_SECONDS = 60 * 60


def _key(service_id: str) -> str:
    return f"{KEY_PREFIX}{service_id}"


def _get_redis():
    """Shared client, or None before ``init_redis`` has run (tests, CLI)."""
    try:
        from app.core.redis import get_redis_client

        return get_redis_client()
    except Exception:
        return None


def _value(is_published: bool, tier_ids: Optional[Iterable]) -> str:
    return json.dumps(
        {"is_published": bool(is_published), "tier_ids": [str(t) for t in (tier_ids or [])]}
    )


async def write_service(service: Service) -> None:
    """Mirror one service's published status and Tiers after commit."""
    redis = _get_redis()
    if redis is None:
        return
    try:
        await redis.set(_key(service.service_id), _value(service.is_published, service.tier_ids))
    except Exception as exc:
        logger.error(
            "Service %s access Redis write failed; inference may serve a stale "
            "published state until its cache expires: %s",
            service.service_id, exc,
        )


async def mark_deleted(service_id: str) -> None:
    """Leave an unpublished marker for a deleted service (see module docstring)."""
    redis = _get_redis()
    if redis is None:
        return
    try:
        await redis.set(_key(service_id), _value(False, []), ex=DELETED_TTL_SECONDS)
    except Exception as exc:
        logger.error("Service %s access Redis delete marker failed: %s", service_id, exc)


async def rebuild_all(session: AsyncSession) -> Optional[int]:
    """Rewrite every live service and remove keys for services that are gone."""
    redis = _get_redis()
    if redis is None:
        return None
    result = await session.execute(
        select(Service.service_id, Service.is_published, Service.tier_ids).where(
            Service.deleted_at.is_(None)
        )
    )
    rows = list(result.all())
    live = {_key(r.service_id) for r in rows}
    # count=1000: SCAN walks the whole keyspace, which other services share.
    stale = [
        k async for k in redis.scan_iter(match=f"{KEY_PREFIX}*", count=1000)
        if k not in live
    ]
    pipe = redis.pipeline()
    if stale:
        pipe.delete(*stale)
    for r in rows:
        pipe.set(_key(r.service_id), _value(r.is_published, r.tier_ids))
    await pipe.execute()
    return len(rows)
