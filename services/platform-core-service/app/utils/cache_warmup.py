import logging

from app.core.database import get_primary_session_factory
from app.services import service_access_redis
from app.services.pay_per_use import inference_type_cache, tier_redis

logger = logging.getLogger(__name__)

async def warmup_inference_types() -> None:
    try:
        async with get_primary_session_factory()() as session:
            # sweep=True: a delete that landed while this process was down would
            # otherwise leave a stale per-name key answering lookups. Once
            # per process, so the scan is affordable here.
            types = await inference_type_cache.rebuild(session, sweep=True)
        logger.info("Inference type cache warmed: %d types.", len(types))
    except Exception as exc:
        # Never block startup on cache warming — every read has a DB fallback.
        logger.warning("Inference type cache warm-up skipped: %s", exc)


async def warmup_tiers() -> None:
    try:
        async with get_primary_session_factory()() as session:
            count = await tier_redis.rebuild_all(session)
        logger.info("Tier Redis keys rebuilt: %s tiers.", count)
    except Exception as exc:
        # auth-service fails open on a missing key, so log loudly but don't block startup.
        logger.error("Tier Redis rebuild failed; tier status and rate limits are not enforced: %s", exc)


async def warmup_service_access() -> None:
    try:
        async with get_primary_session_factory()() as session:
            count = await service_access_redis.rebuild_all(session)
        logger.info("Service access Redis keys rebuilt: %s services.", count)
    except Exception as exc:
        # inference-service falls back to its cached copy on a missing key.
        logger.error("Service access Redis rebuild failed; unpublish/Tier changes reach inference only after its cache expires: %s", exc)


async def warmup_cache() -> None:
    await warmup_inference_types()
    await warmup_tiers()
    await warmup_service_access()
