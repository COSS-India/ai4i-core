"""AI4IDS-3603: an unpublish or Tier change must take effect on the next
request, not when the resolver's in-memory cache expires. The resolver overlays
platform-core's core:service_access:{id} key on the cached service info."""

import asyncio
import json
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, ".")

import inference.inference_server_resolver as resolver_mod
from inference.inference_server_resolver import InferenceServerResolver


CACHED = {"name": "svc", "endpoint": "http://x", "is_published": True, "tier_ids": ["gold"]}


@pytest.fixture(autouse=True)
def _reset_backoff(monkeypatch):
    monkeypatch.setattr(resolver_mod, "_access_down_until", 0.0)


def _resolver(monkeypatch, redis_get):
    redis = MagicMock()
    redis.get = redis_get
    monkeypatch.setattr(resolver_mod, "_get_access_redis", lambda: redis)
    r = InferenceServerResolver()
    r._query_model_management_service = AsyncMock(return_value=dict(CACHED))
    return r


def test_unpublished_in_redis_overrides_cached_published(monkeypatch):
    r = _resolver(monkeypatch, AsyncMock(return_value=json.dumps({"is_published": False, "tier_ids": ["gold"]})))
    asyncio.run(r.resolve_service("svc"))  # warm the cache

    info = asyncio.run(r.resolve_service("svc"))

    assert info["is_published"] is False
    assert r._query_model_management_service.await_count == 1  # still a cache hit
    assert r._memory_cache["svc"][0]["is_published"] is True  # cached dict not mutated


def test_tier_change_in_redis_overrides_cached_tiers(monkeypatch):
    r = _resolver(monkeypatch, AsyncMock(return_value=json.dumps({"is_published": True, "tier_ids": ["silver"]})))

    info = asyncio.run(r.resolve_service("svc"))

    assert info["tier_ids"] == ["silver"]


def test_republished_in_redis_overrides_cached_unpublished(monkeypatch):
    r = _resolver(monkeypatch, AsyncMock(return_value=json.dumps({"is_published": True, "tier_ids": []})))
    r._query_model_management_service = AsyncMock(return_value={**CACHED, "is_published": False})

    assert asyncio.run(r.resolve_service("svc"))["is_published"] is True


@pytest.mark.parametrize("redis_get", [
    AsyncMock(return_value=None),
    AsyncMock(side_effect=ConnectionError("down")),
    AsyncMock(return_value="not json"),
])
def test_missing_or_unreadable_key_keeps_cached_state(monkeypatch, redis_get):
    r = _resolver(monkeypatch, redis_get)

    info = asyncio.run(r.resolve_service("svc"))

    assert info["is_published"] is True
    assert info["tier_ids"] == ["gold"]


def test_reads_the_platform_core_key(monkeypatch):
    get = AsyncMock(return_value=None)
    r = _resolver(monkeypatch, get)

    asyncio.run(r.resolve_service("svc-1"))

    get.assert_awaited_once_with("core:service_access:svc-1")


def test_redis_error_backs_off_then_retries(monkeypatch):
    get = AsyncMock(side_effect=ConnectionError("down"))
    r = _resolver(monkeypatch, get)
    now = [1000.0]
    monkeypatch.setattr(resolver_mod.time, "monotonic", lambda: now[0])

    asyncio.run(r.resolve_service("svc"))
    asyncio.run(r.resolve_service("svc"))  # inside the backoff: Redis not called
    assert get.await_count == 1

    now[0] += resolver_mod._ACCESS_BACKOFF_SECONDS + 1
    get.side_effect = None
    get.return_value = json.dumps({"is_published": False, "tier_ids": []})

    assert asyncio.run(r.resolve_service("svc"))["is_published"] is False
    assert get.await_count == 2


def test_bad_json_does_not_back_off(monkeypatch):
    get = AsyncMock(return_value="not json")
    r = _resolver(monkeypatch, get)

    asyncio.run(r.resolve_service("svc"))
    asyncio.run(r.resolve_service("svc"))

    assert get.await_count == 2
