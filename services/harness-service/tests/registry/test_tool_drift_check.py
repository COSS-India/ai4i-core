"""Scheduled tool drift check: one server's failure doesn't stop the others,
a failed discovery changes nothing, a change found by the job sends the tool
back to draft (system actor), and only the lock holder runs a tick."""

import asyncio
import contextlib
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text

from ai4i_core.exceptions import AppError
from app.registry.services import drift_check, tool_service
from tests.registry.support import A, B, published_server, usage_tool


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
        changed = SimpleNamespace(changes=[SimpleNamespace(name="get_usage")])

        async def refresh(session, scope, server_id, discoverer, trust_empty=True):
            if server_id == down.id:
                raise AppError("Tool gateway is unavailable.", code="TOOL_GATEWAY_UNAVAILABLE", status_code=503)
            if server_id == broken.id:
                raise RuntimeError("boom")
            return changed

        refresh_mock = AsyncMock(side_effect=refresh)
        monkeypatch.setattr(drift_check.tool_service, "refresh_server", refresh_mock)

        result = await drift_check.run_check(_FakeSession, discoverer=None)

        assert refresh_mock.await_count == 3
        assert result.checked == 1
        assert result.changed == 1
        assert result.failed == [down.id, broken.id]

    async def test_refresh_runs_as_system_actor_in_server_tenant(self, servers, monkeypatch):
        refresh_mock = AsyncMock(return_value=SimpleNamespace(changes=[]))
        monkeypatch.setattr(drift_check.tool_service, "refresh_server", refresh_mock)

        await drift_check.run_check(_FakeSession, discoverer=None)

        scopes = {call.args[2]: call.args[1] for call in refresh_mock.await_args_list}
        for s in servers:
            scope = scopes[s.id]
            assert scope.tenant_id == s.tenant_id
            assert scope.is_admin
            assert scope.can_write
            assert scope.user_id == drift_check.SYSTEM_ACTOR
        # An empty discovery may be a server starting up: the check doesn't trust it.
        assert all(call.kwargs == {"trust_empty": False} for call in refresh_mock.await_args_list)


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
            await drift_check.run_forever(_FakeSession, redis, discoverer=None)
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
            await drift_check.run_forever(_FakeSession, redis, discoverer=None)
        run.assert_awaited_once()


# ── live DB: the real refresh path with a mocked gateway ──────────────────


def _factory(session):
    @contextlib.asynccontextmanager
    async def factory():
        yield session

    return factory


@pytest.mark.asyncio
class TestRunCheckDb:
    async def test_a_change_is_a_new_draft_version_and_a_failed_discovery_changes_nothing(self, session, gateway):
        changed_server, changed_tool = await published_server(session, gateway, scope=A)
        down_server, down_tool = await published_server(session, gateway, scope=B)
        await session.execute(
            text("UPDATE tool_servers SET config = jsonb_set(config, '{endpoint_url}', '\"https://down.tools.test/mcp\"') "
                 "WHERE id = :id"),
            {"id": down_server.id},
        )
        gateway.upstream.tools = [usage_tool(description="Usage, in INR")]
        real_discover = gateway.discoverer.discover

        async def discover(request):
            if "down.tools.test" in request.endpoint_url:
                raise AppError("Tool gateway is unavailable.", code="TOOL_GATEWAY_UNAVAILABLE", status_code=503)
            return await real_discover(request)

        gateway.discoverer.discover = discover
        result = await drift_check.run_check(_factory(session), discoverer=gateway.discoverer)

        assert down_server.id in result.failed
        rows = (await session.execute(
            text("SELECT tool_id, version, status, created_by FROM tool_versions WHERE tool_id IN (:a, :b)"),
            {"a": changed_tool.id, "b": down_tool.id},
        )).all()
        state = {(r.tool_id, r.version): (r.status, r.created_by) for r in rows}
        # The change is a new draft version; version 1 keeps running.
        assert state[(changed_tool.id, 2)] == ("draft", drift_check.SYSTEM_ACTOR)
        assert state[(changed_tool.id, 1)][0] == "published"
        assert {k: v[0] for k, v in state.items() if k[0] == down_tool.id} == {(down_tool.id, 1): "published"}


    async def test_a_server_that_lists_no_tools_keeps_them(self, session, gateway):
        server, tool = await published_server(session, gateway, scope=A)
        gateway.upstream.tools = []
        result = await drift_check.run_check(_factory(session), discoverer=gateway.discoverer)
        assert server.id in result.failed
        assert (await tool_service.get_tool(session, A, tool.id)).removed_at is None
        # A refresh by hand trusts it.
        data = await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
        assert [c.change for c in data.changes] == ["removed"]


def test_drift_interval_has_a_floor():
    import pydantic
    from app.core.config import Settings

    with pytest.raises(pydantic.ValidationError):
        Settings(environment="test", tool_drift_check_interval_s=0)
