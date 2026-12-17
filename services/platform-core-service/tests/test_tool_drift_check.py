"""Scheduled tool drift check: one server's failure doesn't stop the others,
a failed discovery blocks nothing, drift found by the job blocks and audits
under the system actor, and only the lock holder runs a tick."""

import asyncio
import contextlib
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, text

from app.core.exceptions import AppError
from app.models.agent_registry.agent import RegistryAudit
from app.schemas.agent_registry.tool import DiscoverResult
from app.services.agent_registry import drift_check, tool_service
from tests.test_agent_registry_db import (  # noqa: F401  (fixtures)
    A,
    B,
    _crypto_key,
    _def,
    _published_server,
    session,
)


class _FakeSession:
    def __init__(self):
        self.rollback = AsyncMock()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _server(tenant_id):
    return SimpleNamespace(id=uuid.uuid4(), tenant_id=tenant_id)


@pytest.fixture
def servers(monkeypatch):
    rows = [_server(1), _server(None), _server(2)]

    class _Repo:
        def __init__(self, _session):
            pass

        async def list_active_servers(self):
            return rows

    monkeypatch.setattr(drift_check, "ToolRepository", _Repo)
    return rows


@pytest.mark.asyncio
class TestRunCheck:
    async def test_failures_do_not_stop_other_servers(self, servers, monkeypatch):
        down, ok, broken = servers
        blocked = SimpleNamespace(blocked=[SimpleNamespace(name="get_usage")])

        async def refresh(session, scope, server_id, http_client):
            if server_id == down.id:
                raise AppError("Tool gateway is unavailable.", code="TOOL_GATEWAY_UNAVAILABLE", status_code=503)
            if server_id == broken.id:
                raise RuntimeError("boom")
            return blocked

        refresh_mock = AsyncMock(side_effect=refresh)
        monkeypatch.setattr(drift_check.tool_service, "refresh_server", refresh_mock)

        result = await drift_check.run_check(_FakeSession, http_client=None)

        assert refresh_mock.await_count == 3
        assert result.checked == 1
        assert result.blocked == 1
        assert result.failed == [down.id, broken.id]

    async def test_refresh_runs_as_system_actor_in_server_tenant(self, servers, monkeypatch):
        refresh_mock = AsyncMock(return_value=SimpleNamespace(blocked=[]))
        monkeypatch.setattr(drift_check.tool_service, "refresh_server", refresh_mock)

        await drift_check.run_check(_FakeSession, http_client=None)

        scopes = {call.args[2]: call.args[1] for call in refresh_mock.await_args_list}
        for s in servers:
            scope = scopes[s.id]
            assert scope.tenant_id == s.tenant_id
            assert scope.is_admin
            assert scope.can_write
            assert scope.user_id == drift_check.SYSTEM_ACTOR


@pytest.mark.asyncio
class TestLoop:
    async def _one_tick(self, monkeypatch, lock_won):
        redis = SimpleNamespace(set=AsyncMock(return_value=lock_won))
        run = AsyncMock()
        monkeypatch.setattr(drift_check, "run_check", run)
        monkeypatch.setattr(drift_check.settings, "tool_drift_check_interval_s", 21600)

        async def stop(_):
            raise asyncio.CancelledError

        monkeypatch.setattr(drift_check.asyncio, "sleep", stop)
        with pytest.raises(asyncio.CancelledError):
            await drift_check.run_forever(_FakeSession, redis, http_client=None)
        return redis, run

    async def test_lock_holder_runs_check(self, monkeypatch):
        redis, run = await self._one_tick(monkeypatch, lock_won=True)
        run.assert_awaited_once()
        kwargs = redis.set.await_args.kwargs
        assert kwargs["nx"] is True
        assert kwargs["px"] == 21600 * 1000 - drift_check.LOCK_MARGIN_MS

    async def test_other_pods_skip(self, monkeypatch):
        _, run = await self._one_tick(monkeypatch, lock_won=None)
        run.assert_not_awaited()

    async def test_tick_error_keeps_loop_alive(self, monkeypatch):
        redis = SimpleNamespace(set=AsyncMock(side_effect=[ConnectionError("redis down"), True]))
        run = AsyncMock()
        monkeypatch.setattr(drift_check, "run_check", run)
        sleeps = []

        async def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 2:
                raise asyncio.CancelledError

        monkeypatch.setattr(drift_check.asyncio, "sleep", sleep)
        with pytest.raises(asyncio.CancelledError):
            await drift_check.run_forever(_FakeSession, redis, http_client=None)
        run.assert_awaited_once()


# ── live DB: the real refresh path with a mocked gateway ──────────────────


def _factory(session):
    @contextlib.asynccontextmanager
    async def factory():
        yield session

    return factory


@pytest.mark.asyncio
class TestRunCheckDb:
    async def test_drift_blocks_and_failed_discovery_blocks_nothing(self, session, monkeypatch):
        drifted, drifted_tool, _ = await _published_server(session, monkeypatch, scope=A)
        unreachable, unreachable_tool, _ = await _published_server(session, monkeypatch, scope=B)
        await session.execute(
            text("UPDATE tool_servers SET endpoint_url = 'https://down.example' WHERE id = :id"),
            {"id": unreachable.id},
        )

        changed = DiscoverResult(protocol_version="2025-11-25", tools=[_def(description="Usage, in INR")])

        async def discover(http_client, *, endpoint_url, **_):
            if endpoint_url == "https://crm.example":
                return changed
            raise AppError("Tool gateway is unavailable.", code="TOOL_GATEWAY_UNAVAILABLE", status_code=503)

        monkeypatch.setattr(tool_service.tool_gateway_client, "discover", AsyncMock(side_effect=discover))

        result = await drift_check.run_check(_factory(session), http_client=None)

        assert unreachable.id in result.failed
        statuses = dict((await session.execute(
            text("SELECT id, status FROM tools WHERE id IN (:a, :b)"),
            {"a": drifted_tool.id, "b": unreachable_tool.id},
        )).all())
        assert statuses[drifted_tool.id] == "blocked"
        assert statuses[unreachable_tool.id] == "active"

        audit = (await session.execute(
            select(RegistryAudit).where(
                RegistryAudit.entity_id.in_([drifted_tool.id, unreachable_tool.id]),
                RegistryAudit.action == "block",
            )
        )).scalars().all()
        assert [(a.entity_id, a.actor, a.after["reason"]) for a in audit] == [
            (drifted_tool.id, drift_check.SYSTEM_ACTOR, "definition_changed")
        ]


def test_drift_interval_has_a_floor():
    import pydantic
    from app.core.config import CoreSettings as Settings

    with pytest.raises(pydantic.ValidationError):
        Settings(tool_drift_check_interval_s=0)
