"""
Auth-service cache — extends shared CacheService with auth-specific operations.

Uses a single Redis logical DB; keys are distinguished by prefix.
"""

import json
import logging
import time
from typing import Optional

import redis.asyncio as aioredis
from redis.exceptions import ResponseError
from ai4i_core.bootstrap.cache import CacheService as _BaseCacheService

from app.core.config import settings
from app.core.constants import RUN_TOKEN_MAX_TTL_SECONDS

logger = logging.getLogger(__name__)

# Redis key pattern: auth:apikey:{api_key}
# Defined once here — no other file should construct this key manually.
REDIS_API_KEY_PREFIX = "auth:apikey:"

# Redis key pattern: auth:app:{app_id}:policy_ids -> JSON list of policy IDs.
# Written by auth-service on application create/update; read by inference-service
# to resolve which policies apply to a request without an extra API call.
REDIS_APP_POLICY_PREFIX = "auth:app:"

# Redis key pattern: auth:logout:{user_id} -> unix timestamp of last logout.
# Access tokens issued before this timestamp are considered revoked.
REDIS_LOGOUT_PREFIX = "auth:logout:"

# Redis key pattern: core:tier:{tier_id} -> HASH status, rate_limit (absent = no limit).
# Written by platform-core (tier_redis.py); auth only repairs a missing key.
# Same TTL as platform-core's write, so a stale value self-corrects from the DB.
REDIS_TIER_PREFIX = "core:tier:"
REDIS_TIER_TTL_SECONDS = 10 * 60

# Run-token revocation markers, checked by /validate for every run-token call
# (LLM calls via the gateway, tool calls via harness-service's tool gateway, which does
# not cache validation). run:revoked:{run_id} (TTL = max run-token lifetime),
# agent:revoked:{agent_id} (no TTL; removed on un-suspend).
REDIS_RUN_REVOKED_PREFIX = "run:revoked:"
REDIS_AGENT_REVOKED_PREFIX = "agent:revoked:"

# Redis key pattern: auth:run:apikey:{run_id} -> the API key value the run
# was started with. Written at run-token mint; lets /auth/validate read that
# key's cached hash (budget/quota/tier flags) without a DB lookup.
REDIS_RUN_API_KEY_PREFIX = "auth:run:apikey:"

# HSET only when the field already exists on the hash — one atomic step, so
# a hash evicted between the check and the write is never recreated as a
# partial, TTL-less entry. Returns 1 if written, 0 otherwise.
_HSET_IF_FIELD_EXISTS = """
if redis.call('HEXISTS', KEYS[1], ARGV[1]) == 1 then
  redis.call('HSET', KEYS[1], ARGV[1], ARGV[2])
  return 1
end
return 0
"""

# HSET + EXPIRE only when the key does not exist yet — hashes have no whole-key
# NX. ARGV[1] is the TTL, the rest are field/value pairs.
_HSET_IF_KEY_ABSENT = """
if redis.call('EXISTS', KEYS[1]) == 0 then
  redis.call('HSET', KEYS[1], unpack(ARGV, 2))
  redis.call('EXPIRE', KEYS[1], ARGV[1])
  return 1
end
return 0
"""


class CacheService(_BaseCacheService):
    """Extends shared CacheService with auth-specific token caching."""

    def __init__(self, redis: aioredis.Redis) -> None:
        super().__init__(redis)

    async def set_api_key_cache(self, api_key: str, ttl_seconds: int, data: dict) -> None:
        """Store api_key metadata as a Redis hash. TTL set atomically via pipeline.

        HSET is additive — it never clears a field just because ``data`` omits it. Every
        caller here is writing a fresh, valid payload, which is incompatible with a
        leftover is_already_invalid="1" tombstone from a prior miss, so that field is
        explicitly cleared too, unless ``data`` itself is the tombstone write.
        """
        mapping = dict(data)
        if "permissions" in mapping and not isinstance(mapping["permissions"], str):
            mapping["permissions"] = json.dumps(mapping["permissions"])
        mapping = {k: str(v) if v is not None else "" for k, v in mapping.items()}
        key = f"{REDIS_API_KEY_PREFIX}{api_key}"
        async with self._redis.pipeline(transaction=True) as pipe:
            await pipe.hset(key, mapping=mapping)
            if "is_already_invalid" not in mapping:
                await pipe.hdel(key, "is_already_invalid")
            await pipe.expire(key, ttl_seconds)
            await pipe.execute()

    async def get_api_key_cache(self, api_key: str) -> Optional[dict]:
        """Return cached metadata dict, or None on miss/expiry."""
        data = await self._redis.hgetall(f"{REDIS_API_KEY_PREFIX}{api_key}")
        if not data:
            return None
        if "permissions" in data:
            try:
                data["permissions"] = json.loads(data["permissions"])
            except (json.JSONDecodeError, ValueError):
                data["permissions"] = []
        return data

    async def get_tier_cache(self, tier_id: str) -> Optional[tuple[str, Optional[int]]]:
        """``(status, rate_limit)``, or None on a miss, Redis error or bad value."""
        try:
            status, rate_limit = await self._redis.hmget(f"{REDIS_TIER_PREFIX}{tier_id}", "status", "rate_limit")
            if status is None:
                return None
            return status, int(rate_limit) if rate_limit is not None else None
        except Exception as exc:
            logger.warning("Tier %s Redis read failed: %s", tier_id, exc)
            return None

    async def set_tier_cache(self, tier_id: str, status: str, rate_limit: Optional[int]) -> None:
        """Write back a tier read from the DB, only if the key is still absent,
        so it never overwrites platform-core. Best-effort."""
        fields = ["status", status]
        if rate_limit is not None:
            fields += ["rate_limit", str(rate_limit)]
        try:
            await self._redis.eval(
                _HSET_IF_KEY_ABSENT, 1, f"{REDIS_TIER_PREFIX}{tier_id}", REDIS_TIER_TTL_SECONDS, *fields
            )
        except Exception as exc:
            logger.warning("Tier %s Redis write-back failed: %s", tier_id, exc)

    async def delete_api_key_cache(self, api_key: str) -> None:
        """Immediately invalidate an API key — used on revocation."""
        await self._redis.delete(f"{REDIS_API_KEY_PREFIX}{api_key}")

    async def set_logout_timestamp(self, user_id: str, ttl_seconds: int) -> None:
        """Record a global logout for user_id. Tokens with iat before this are revoked.

        TTL matches the access-token lifetime — once it elapses, any token
        issued before the logout has expired on its own anyway.
        """
        await self._redis.setex(f"{REDIS_LOGOUT_PREFIX}{user_id}", ttl_seconds, str(int(time.time())))

    async def revoke_all_sessions(self, user_id: str) -> None:
        """Reject any access or run token already issued for user_id. TTL is
        the longer of the two lifetimes (see set_logout_timestamp)."""
        await self.set_logout_timestamp(
            user_id,
            ttl_seconds=max(settings.access_token_expire_minutes * 60, RUN_TOKEN_MAX_TTL_SECONDS),
        )

    async def get_logout_timestamp(self, user_id: str) -> Optional[float]:
        """Return the unix timestamp of the user's last logout, or None if none/expired."""
        value = await self._redis.get(f"{REDIS_LOGOUT_PREFIX}{user_id}")
        return float(value) if value else None

    async def revoke_run(self, run_id: str) -> None:
        await self._redis.setex(f"{REDIS_RUN_REVOKED_PREFIX}{run_id}", RUN_TOKEN_MAX_TTL_SECONDS, "1")

    async def revoke_agent(self, agent_id: str) -> None:
        await self._redis.set(f"{REDIS_AGENT_REVOKED_PREFIX}{agent_id}", "1")

    async def unrevoke_agent(self, agent_id: str) -> None:
        await self._redis.delete(f"{REDIS_AGENT_REVOKED_PREFIX}{agent_id}")

    async def is_run_revoked(self, run_id: str, agent_id: str) -> bool:
        """True if the run or its agent carries a revoke marker."""
        return await self._redis.exists(
            f"{REDIS_RUN_REVOKED_PREFIX}{run_id}", f"{REDIS_AGENT_REVOKED_PREFIX}{agent_id}"
        ) > 0

    async def set_run_api_key(self, run_id: str, api_key: str, ttl_seconds: int) -> None:
        await self._redis.setex(f"{REDIS_RUN_API_KEY_PREFIX}{run_id}", ttl_seconds, api_key)

    async def get_run_api_key(self, run_id: str) -> Optional[str]:
        return await self._redis.get(f"{REDIS_RUN_API_KEY_PREFIX}{run_id}")

    async def set_app_policy_ids(self, app_id: int, policy_ids: list) -> None:
        """Persist the application's policy_id list so inference-service can read it
        without an extra API call. No TTL — the value is managed explicitly on
        application create/update and deleted on application delete."""
        try:
            await self._redis.set(
                f"{REDIS_APP_POLICY_PREFIX}{app_id}:policy_ids",
                json.dumps(policy_ids or []),
            )
        except Exception as exc:
            logger.warning("Failed to set app policy_ids for app_id=%s: %s", app_id, exc)

    async def set_app_service_fallbacks(self, app_id: int, service_fallbacks: dict) -> None:
        """Persist the application's service_fallbacks map
        ({service_id: [fallback service_id, ...]}) for inference-service.
        No TTL — written on application create/update, same as policy_ids."""
        try:
            await self._redis.set(
                f"{REDIS_APP_POLICY_PREFIX}{app_id}:service_fallbacks",
                json.dumps(service_fallbacks or {}),
            )
        except Exception as exc:
            logger.warning("Failed to set app service_fallbacks for app_id=%s: %s", app_id, exc)

    async def get_app_policy_ids(self, app_id: int) -> Optional[list]:
        """Return the cached policy_id list for an application, or None on miss."""
        try:
            raw = await self._redis.get(f"{REDIS_APP_POLICY_PREFIX}{app_id}:policy_ids")
            return json.loads(raw) if raw is not None else None
        except Exception as exc:
            logger.warning("Failed to get app policy_ids for app_id=%s: %s", app_id, exc)
            return None

    async def patch_api_key_cache_field(self, api_key: str, field: str, value: str) -> bool:
        """Update a single field on an existing API key hash. No-op if key is absent from Redis."""
        key = f"{REDIS_API_KEY_PREFIX}{api_key}"
        if await self._redis.exists(key):
            try:
                await self._redis.hset(key, field, value)
            except ResponseError:
                logger.warning("Skipping HSET on non-hash key %s — stale/legacy data, deleting", key)
                await self._redis.delete(key)
                return False
            return True
        return False

    async def patch_api_key_cache_field_if_present(
        self, api_key: str, field: str, value: str
    ) -> bool:
        """Like patch_api_key_cache_field, but only overwrites ``field`` when
        the hash already has it — a hash without the field is left exactly
        as it is. Returns True only when the field was written."""
        key = f"{REDIS_API_KEY_PREFIX}{api_key}"
        try:
            return bool(await self._redis.eval(_HSET_IF_FIELD_EXISTS, 1, key, field, value))
        except ResponseError:
            logger.warning("Skipping HSET on non-hash key %s — stale/legacy data, deleting", key)
            await self._redis.delete(key)
            return False

    async def delete_api_key_cache_field(self, api_key: str, field: str) -> None:
        """Remove a single field from an existing API key hash (e.g. quota-* on month rollover)."""
        key = f"{REDIS_API_KEY_PREFIX}{api_key}"
        try:
            await self._redis.hdel(key, field)
        except ResponseError:
            logger.warning("Skipping HDEL on non-hash key %s — stale/legacy data, deleting", key)
            await self._redis.delete(key)

    async def delete_api_key_cache_fields(self, api_key: str, fields: list[str]) -> None:
        """Remove multiple fields from an API key hash in a single HDEL call."""
        if fields:
            key = f"{REDIS_API_KEY_PREFIX}{api_key}"
            try:
                await self._redis.hdel(key, *fields)
            except ResponseError:
                logger.warning("Skipping HDEL on non-hash key %s — stale/legacy data, deleting", key)
                await self._redis.delete(key)

    async def delete_api_key_cache_fields_bulk(
        self, api_keys: list[str], fields: list[str], *, chunk_size: int = 5
    ) -> None:
        """Same as delete_api_key_cache_fields but across many keys, pipelined
        in chunks instead of one HDEL round-trip per key. Used when an
        operation needs to clear the same fields for many API keys at once
        (e.g. the monthly quota-reset cron) — HDEL is idempotent, so if a
        chunk fails partway through it's safe to just retry the whole call."""
        if not fields or not api_keys:
            return
        for start in range(0, len(api_keys), chunk_size):
            chunk = api_keys[start : start + chunk_size]
            try:
                async with self._redis.pipeline(transaction=False) as pipe:
                    for api_key in chunk:
                        pipe.hdel(f"{REDIS_API_KEY_PREFIX}{api_key}", *fields)
                    await pipe.execute()
            except ResponseError:
                # A non-hash (stale/legacy) key in this chunk failed its HDEL — the
                # pipeline aborts that command but others in the chunk still applied.
                # Fall back to the single-key path for this chunk so each key gets
                # its own error handling (delete-if-non-hash) instead of silently
                # skipping the whole chunk.
                logger.warning(
                    "Bulk HDEL chunk hit a non-hash key — retrying chunk one key at a time"
                )
                for api_key in chunk:
                    await self.delete_api_key_cache_fields(api_key, fields)
