"""core:service_access:{id} is what inference-service gates published status
and Tiers on per request (AI4IDS-3603), so every service write must land there."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import service_access_redis


UPDATED = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)


def _service(service_id="svc-1", is_published=True, tier_ids=("t1",), updated_at=UPDATED):
    return SimpleNamespace(
        service_id=service_id, is_published=is_published,
        tier_ids=list(tier_ids), updated_at=updated_at,
    )


def _redis(existing_keys=()):
    pipe = MagicMock()
    pipe.execute = AsyncMock()
    redis = MagicMock()
    redis.set = AsyncMock()
    redis.pipeline.return_value = pipe

    async def scan_iter(match, count=None):
        for k in existing_keys:
            yield k

    redis.scan_iter = scan_iter
    return redis, pipe


@pytest.mark.asyncio
class TestWriteService:
    async def test_writes_published_and_tiers_without_ttl(self, monkeypatch):
        redis, _ = _redis()
        monkeypatch.setattr(service_access_redis, "_get_redis", lambda: redis)

        await service_access_redis.write_service(_service(is_published=False, tier_ids=["t1", "t2"]))

        key, value = redis.set.await_args.args
        assert key == "core:service_access:svc-1"
        assert json.loads(value) == {
            "is_published": False, "tier_ids": ["t1", "t2"], "updated_at": UPDATED.isoformat(),
        }
        assert "ex" not in redis.set.await_args.kwargs

    async def test_none_tiers_written_as_empty_list(self, monkeypatch):
        redis, _ = _redis()
        monkeypatch.setattr(service_access_redis, "_get_redis", lambda: redis)
        svc = _service()
        svc.tier_ids = None

        await service_access_redis.write_service(svc)

        assert json.loads(redis.set.await_args.args[1])["tier_ids"] == []

    async def test_missing_updated_at_written_as_null(self, monkeypatch):
        redis, _ = _redis()
        monkeypatch.setattr(service_access_redis, "_get_redis", lambda: redis)

        await service_access_redis.write_service(_service(updated_at=None))

        assert json.loads(redis.set.await_args.args[1])["updated_at"] is None

    async def test_redis_failure_does_not_raise(self, monkeypatch):
        redis, _ = _redis()
        redis.set.side_effect = ConnectionError("down")
        monkeypatch.setattr(service_access_redis, "_get_redis", lambda: redis)

        await service_access_redis.write_service(_service())

    async def test_no_redis_is_a_noop(self, monkeypatch):
        monkeypatch.setattr(service_access_redis, "_get_redis", lambda: None)

        await service_access_redis.write_service(_service())


@pytest.mark.asyncio
async def test_mark_deleted_writes_unpublished_marker_with_ttl(monkeypatch):
    redis, _ = _redis()
    monkeypatch.setattr(service_access_redis, "_get_redis", lambda: redis)

    await service_access_redis.mark_deleted("svc-1")

    key, value = redis.set.await_args.args
    assert key == "core:service_access:svc-1"
    written = json.loads(value)
    assert written["is_published"] is False
    assert written["tier_ids"] == []
    # Stamped with the delete time, so it outranks any pod's cached copy.
    assert datetime.fromisoformat(written["updated_at"]) > UPDATED
    assert redis.set.await_args.kwargs["ex"] == service_access_redis.DELETED_TTL_SECONDS


@pytest.mark.asyncio
async def test_rebuild_rewrites_live_services_and_removes_stale_keys(monkeypatch):
    redis, pipe = _redis(existing_keys=["core:service_access:svc-1", "core:service_access:gone"])
    monkeypatch.setattr(service_access_redis, "_get_redis", lambda: redis)
    # Other test modules stub the ORM Service class, so don't build real SQL here.
    monkeypatch.setattr(service_access_redis, "select", MagicMock())
    monkeypatch.setattr(service_access_redis, "Service", MagicMock())
    result = MagicMock()
    result.all.return_value = [_service("svc-1", True, ["t1"]), _service("svc-2", False, [])]
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)

    count = await service_access_redis.rebuild_all(session)

    assert count == 2
    pipe.delete.assert_called_once_with("core:service_access:gone")
    written = {c.args[0]: json.loads(c.args[1]) for c in pipe.set.call_args_list}
    assert written == {
        "core:service_access:svc-1": {
            "is_published": True, "tier_ids": ["t1"], "updated_at": UPDATED.isoformat(),
        },
        "core:service_access:svc-2": {
            "is_published": False, "tier_ids": [], "updated_at": UPDATED.isoformat(),
        },
    }
    pipe.execute.assert_awaited_once()
