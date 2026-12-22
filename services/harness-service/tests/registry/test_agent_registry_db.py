"""Live-DB tests for the tool and agent registry: the immutability triggers,
and the registry flows end to end through the real repositories (create →
publish → drift block → agent publish → internal resolution), including
cross-tenant 404s.

Runs against the harness test database (tests/conftest.py: every harness
revision applied), inside a transaction that is always rolled back (services'
commits become savepoint releases); the tests skip when Postgres or Redis
isn't reachable.
"""

import base64
import os
import uuid
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core import crypto
from ai4i_core.exceptions import AppError, EntityNotFoundError, ValidationError
from app.registry.models.agent import RegistryAudit
from tests.registry.conftest import register_model_service
from app.registry.schemas.agent import AgentCreate, AgentVersionBody, AgentVersionCreate
from app.registry.schemas.tool import (
    DiscoverResult,
    DiscoveredTool,
    ToolCredentialCreate,
    ToolServerCreate,
)
from app.registry.services import agent_service, resolve as internal_service, tool_service
from app.registry.services.listing import list_query
from app.registry.services.scope import CallerScope

TENANT_A, TENANT_B = 990301, 990302
A = CallerScope(tenant_id=TENANT_A, is_admin=False, can_write=True, user_id="user-a")
B = CallerScope(tenant_id=TENANT_B, is_admin=False, can_write=True, user_id="user-b")
SECRET = "db-test-upstream-secret"

SPEC = {
    "instructions": "Answer usage questions.",
    "graph": "react",
    "llm": {"temperature": 0.2, "max_tokens": 2048, "parallel_tool_calls": False},
    "limits": {
        "max_steps": 20, "max_tool_calls": 30, "max_input_tokens": 200000,
        "max_output_tokens": 20000, "max_wall_clock_s": 300, "max_same_call_repeats": 2,
    },
    "output": {"json_schema": None},
}



async def _listed(list_fn, owner="all"):
    """The items of a registry list for one owner filter."""
    return (await list_fn(list_query(owner))).items


async def _in_savepoint(session, statement, params):
    """Run one statement in its own savepoint, so a failure doesn't end the test's transaction."""
    async with session.begin_nested():
        await session.execute(statement, params)


@pytest.fixture(autouse=True)
def _crypto_key():
    crypto.configure_key(base64.b64encode(os.urandom(32)).decode())
    yield
    crypto.configure_key(None)


@pytest_asyncio.fixture()
async def session(test_database):
    url, reason = test_database
    if url is None:
        pytest.skip(f"DB-backed test skipped: {reason}")
    engine = create_async_engine(url)
    conn = await engine.connect()
    trans = await conn.begin()
    try:
        yield AsyncSession(bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False)
    finally:
        await trans.rollback()
        await conn.close()
        await engine.dispose()


def _def(name="get_usage", description="Usage for a month", side_effect="read"):
    return DiscoveredTool(
        upstream_name=name,
        description=description,
        input_schema={"type": "object", "properties": {"month": {"type": "string"}}, "required": ["month"]},
        side_effect=side_effect,
    )


def _gateway(monkeypatch, tools):
    mock = AsyncMock(return_value=DiscoverResult(protocol_version="2025-11-25", tools=tools))
    monkeypatch.setattr(tool_service.discovery, "discover", mock)
    return mock


async def _tool_capable_service(session, *, supports_tools=True) -> str:
    """A published model service as model management reports it."""
    return register_model_service(f"test-registry-svc-{uuid.uuid4().hex[:8]}", supports_tools=supports_tools)


async def _published_server(session, monkeypatch, scope=A, side_effect="read"):
    cred = await tool_service.create_credential(
        session, scope, ToolCredentialCreate(kind="api_key_header", header_name="X-Api-Key", secret=SECRET)
    )
    _gateway(monkeypatch, [_def(side_effect=side_effect)])
    server = await tool_service.create_server(
        session, scope,
        ToolServerCreate(name=f"in.acme.t{uuid.uuid4().hex[:8]}", source_type="mcp_remote",
                         endpoint_url="https://crm.example", credential_id=cred.id),
        discoverer=None,
    )
    tool = server.tools[0]
    tv = await tool_service.publish_tool_version(session, scope, tool.id, 1)
    return server, tool, tv


def _agent_body(service_id, tv_id, approval_mode=None, name="usage-helper"):
    return AgentCreate.model_validate({
        "name": name, "model_service_id": service_id, "spec": SPEC,
        "bindings": [{"tool_version_id": str(tv_id), "exposed_name": "get_usage",
                      "approval_mode": approval_mode, "arg_constraints": {"tenant": "a"}}],
    })


# ── triggers ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestImmutabilityTriggers:
    async def test_published_tool_version_rejects_content_updates(self, session, monkeypatch):
        _, _, tv = await _published_server(session, monkeypatch)
        statement = text("UPDATE tool_versions SET description = 'x' WHERE id = :id")
        with pytest.raises(DBAPIError, match="only the status steps"):
            await _in_savepoint(session, statement, {"id": tv.id})

    async def test_status_steps_published_deprecated_retired(self, session, monkeypatch):
        _, _, tv = await _published_server(session, monkeypatch)
        set_status = text("UPDATE tool_versions SET status = CAST(:s AS registry_version_status) WHERE id = :id")
        with pytest.raises(DBAPIError):
            await _in_savepoint(session, set_status, {"s": "retired", "id": tv.id})
        with pytest.raises(DBAPIError):
            await _in_savepoint(session, set_status, {"s": "draft", "id": tv.id})
        async with session.begin_nested():
            await session.execute(set_status, {"s": "deprecated", "id": tv.id})
        with pytest.raises(DBAPIError):
            await _in_savepoint(session, set_status, {"s": "published", "id": tv.id})
        async with session.begin_nested():
            await session.execute(set_status, {"s": "retired", "id": tv.id})

    async def test_published_tool_version_cannot_be_deleted(self, session, monkeypatch):
        _, _, tv = await _published_server(session, monkeypatch)
        statement = text("DELETE FROM tool_versions WHERE id = :id")
        with pytest.raises(DBAPIError, match="only draft versions can be deleted"):
            await _in_savepoint(session, statement, {"id": tv.id})

    async def test_published_agent_version_and_bindings_are_frozen(self, session, monkeypatch):
        _, _, tv = await _published_server(session, monkeypatch)
        service_id = await _tool_capable_service(session)
        created = await agent_service.create_agent(session, A, _agent_body(service_id, tv.id))
        av = await agent_service.publish_agent_version(session, A, created.agent.id, 1, None)
        statement = text("UPDATE agent_versions SET spec = '{}' WHERE id = :id")
        with pytest.raises(DBAPIError):
            await _in_savepoint(session, statement, {"id": av.id})
        statement = text("UPDATE agent_tool_bindings SET arg_constraints = NULL WHERE agent_version_id = :id")
        with pytest.raises(DBAPIError, match="bindings cannot change"):
            await _in_savepoint(session, statement, {"id": av.id})
        statement = text("INSERT INTO agent_tool_bindings (agent_version_id, exposed_name, tool_version_id)"
                         " VALUES (:av, 'extra', :tv)")
        with pytest.raises(DBAPIError, match="bindings cannot change"):
            await _in_savepoint(session, statement, {"av": av.id, "tv": tv.id})


# ── flows through the real repositories ─────────────────────────────────────


@pytest.mark.asyncio
class TestRegistryFlows:
    async def test_create_server_stores_drafts_and_encrypted_credential(self, session, monkeypatch):
        cred = await tool_service.create_credential(
            session, A, ToolCredentialCreate(kind="bearer", secret=SECRET)
        )
        stored = await session.scalar(text("SELECT secret_enc FROM tool_credentials WHERE id = :id"), {"id": cred.id})
        assert SECRET not in stored
        gateway = _gateway(monkeypatch, [_def(), _def("set_flag", side_effect="write")])
        server = await tool_service.create_server(
            session, A,
            ToolServerCreate(name="in.acme.crm", source_type="mcp_remote", endpoint_url="https://crm.example",
                             credential_id=cred.id),
            discoverer=None,
        )
        assert gateway.await_args.kwargs["credential"]["secret"] == SECRET
        assert sorted(t.name for t in server.tools) == ["get_usage", "set_flag"]
        versions = await tool_service.list_tool_versions(session, A, server.tools[0].id)
        assert [(v.version, v.status) for v in versions] == [(1, "draft")]

    async def test_cross_tenant_reads_and_writes_are_404(self, session, monkeypatch):
        server, tool, _ = await _published_server(session, monkeypatch, scope=A)
        with pytest.raises(EntityNotFoundError):
            await tool_service.get_server(session, B, server.id)
        with pytest.raises(EntityNotFoundError):
            await tool_service.list_tool_versions(session, B, tool.id)
        with pytest.raises(EntityNotFoundError):
            await tool_service.publish_tool_version(session, B, tool.id, 1)
        assert server.id not in {s.id for s in await tool_service.list_servers(session, B)}

    async def test_drift_blocks_tool_until_latest_version_published(self, session, monkeypatch):
        server, tool, _ = await _published_server(session, monkeypatch)
        _gateway(monkeypatch, [_def(description="Usage for a month, in INR")])
        result = await tool_service.refresh_server(session, A, server.id, discoverer=None)
        assert [(b.name, b.reason) for b in result.blocked] == [("get_usage", "definition_changed")]
        assert [(n.name, n.version) for n in result.new_versions] == [("get_usage", 2)]

        audit = (await session.execute(
            select(RegistryAudit).where(RegistryAudit.entity_id == tool.id, RegistryAudit.action == "block")
        )).scalars().all()
        assert len(audit) == 1
        assert audit[0].after["reason"] == "definition_changed"

        # Refreshing again neither re-blocks nor duplicates the draft.
        again = await tool_service.refresh_server(session, A, server.id, discoverer=None)
        assert again.blocked == []
        assert again.new_versions == []

        await tool_service.publish_tool_version(session, A, tool.id, 2)
        status = await session.scalar(text("SELECT status FROM tools WHERE id = :id"), {"id": tool.id})
        assert status == "active"

    async def test_agent_publish_validation_and_internal_resolution(self, session, monkeypatch):
        server, tool, tv = await _published_server(session, monkeypatch)
        service_id = await _tool_capable_service(session)
        created = await agent_service.create_agent(session, A, _agent_body(service_id, tv.id))
        agent_id = created.agent.id

        # No published version yet: the runtime can't resolve it.
        with pytest.raises(EntityNotFoundError):
            await internal_service.resolve_agent(session, agent_id, TENANT_A, None)

        published = await agent_service.publish_agent_version(session, A, agent_id, 1, None)
        assert published.status == "published"
        assert len(published.spec_hash) == 64

        # A published version can't be edited, only copied into a new draft.
        body = AgentVersionBody.model_validate({"model_service_id": service_id, "spec": SPEC, "bindings": []})
        with pytest.raises(AppError) as exc:
            await agent_service.update_agent_version(session, A, agent_id, 1, body)
        assert exc.value.code == "VERSION_IMMUTABLE"
        v2 = await agent_service.create_agent_version(session, A, agent_id, AgentVersionCreate(from_version=1))
        assert (v2.version, v2.status, len(v2.bindings)) == (2, "draft", 1)

        resolved = await internal_service.resolve_agent(session, agent_id, TENANT_A, None)
        assert (resolved.version, resolved.agent_version_id) == (1, published.id)
        assert [t.exposed_name for t in resolved.tools] == ["get_usage"]
        with pytest.raises(EntityNotFoundError):
            await internal_service.resolve_agent(session, agent_id, TENANT_B, None)

        bound = await internal_service.resolve_bound_tool(session, published.id, "get_usage", TENANT_A)
        assert bound.credential.secret == SECRET
        assert bound.credential.header_name == "X-Api-Key"
        assert bound.server.id == server.id
        assert bound.tool_version_id == tv.id
        with pytest.raises(EntityNotFoundError):
            await internal_service.resolve_bound_tool(session, published.id, "get_usage", TENANT_B)
        with pytest.raises(EntityNotFoundError):
            await internal_service.resolve_bound_tool(session, published.id, "not_bound", TENANT_A)

        # Other tenant: every agent route is 404.
        with pytest.raises(EntityNotFoundError):
            await agent_service.get_agent(session, B, agent_id)

    async def test_publish_rejects_blocked_tool_and_non_tool_model(self, session, monkeypatch):
        server, tool, tv = await _published_server(session, monkeypatch)
        service_id = await _tool_capable_service(session, supports_tools=False)
        created = await agent_service.create_agent(session, A, _agent_body(service_id, tv.id))
        _gateway(monkeypatch, [])  # removed upstream → blocked
        await tool_service.refresh_server(session, A, server.id, discoverer=None)
        with pytest.raises(ValidationError) as exc:
            await agent_service.publish_agent_version(session, A, created.agent.id, 1, None)
        assert exc.value.code == "MODEL_NOT_TOOL_CAPABLE"
        assert "is blocked" in exc.value.message

    async def test_binding_other_tenants_tool_is_404(self, session, monkeypatch):
        _, _, tv = await _published_server(session, monkeypatch, scope=B)
        service_id = await _tool_capable_service(session)
        body = _agent_body(service_id, tv.id)
        with pytest.raises(EntityNotFoundError):
            await agent_service.create_agent(session, A, body)

    async def test_write_tool_needs_explicit_never(self, session, monkeypatch):
        _, _, tv = await _published_server(session, monkeypatch, side_effect="write")
        service_id = await _tool_capable_service(session)
        created = await agent_service.create_agent(session, A, _agent_body(service_id, tv.id))
        with pytest.raises(ValidationError) as exc:
            await agent_service.publish_agent_version(session, A, created.agent.id, 1, None)
        assert exc.value.code == "WRITE_TOOL_APPROVAL_REQUIRED"
        ok = await agent_service.create_agent(session, A, _agent_body(service_id, tv.id, "never", name="writer"))
        assert (await agent_service.publish_agent_version(session, A, ok.agent.id, 1, None)).status == "published"
# ── lists and version lifecycle ─────────────────────────────────────────────

ADMIN = CallerScope(tenant_id=TENANT_A, is_admin=True, can_write=True, user_id="admin")


@pytest.mark.asyncio
class TestListsAndLifecycle:
    async def test_server_list_counts_tools_and_blocked(self, session, monkeypatch):
        cred = await tool_service.create_credential(session, A, ToolCredentialCreate(kind="bearer", secret=SECRET))
        _gateway(monkeypatch, [_def(), _def("set_flag", side_effect="write")])
        server = await tool_service.create_server(
            session, A,
            ToolServerCreate(name="in.acme.counts", source_type="mcp_remote", endpoint_url="https://crm.example",
                             credential_id=cred.id),
            discoverer=None,
        )
        get_usage = next(t for t in server.tools if t.name == "get_usage")
        await tool_service.publish_tool_version(session, A, get_usage.id, 1)
        _gateway(monkeypatch, [_def("set_flag", side_effect="write")])  # get_usage removed → blocked
        await tool_service.refresh_server(session, A, server.id, discoverer=None)

        row = next(s for s in await tool_service.list_servers(session, A) if s.id == server.id)
        assert (row.tool_count, row.blocked_count) == (2, 1)

    async def test_bindable_versions_are_own_and_global_only(self, session, monkeypatch):
        _, own_tool, own_tv = await _published_server(session, monkeypatch, scope=A)
        _, _, other_tv = await _published_server(session, monkeypatch, scope=B)
        _gateway(monkeypatch, [_def("search")])
        global_server = await tool_service.create_server(
            session, ADMIN,
            ToolServerCreate.model_validate({"name": f"in.platform.g{uuid.uuid4().hex[:8]}", "source_type": "mcp_remote",
                                             "endpoint_url": "https://search.example", "global": True}),
            discoverer=None,
        )
        global_tool = global_server.tools[0]
        global_tv = await tool_service.publish_tool_version(session, ADMIN, global_tool.id, 1)

        published = {v.id: v for v in await _listed(lambda p: tool_service.list_bindable_versions(session, A, "published", p))}
        assert own_tv.id in published
        assert global_tv.id in published
        assert other_tv.id not in published
        own = published[own_tv.id]
        assert (own.tool_id, own.tool_name, own.side_effect, own.version) == (own_tool.id, "get_usage", "read", 1)
        assert published[global_tv.id].tenant_id is None
        assert published[global_tv.id].tool_server_name == global_server.name

        drafts = await _listed(lambda p: tool_service.list_bindable_versions(session, A, "draft", p))
        assert own_tv.id not in {v.id for v in drafts}

    async def test_agent_list_latest_published_version(self, session, monkeypatch):
        _, _, tv = await _published_server(session, monkeypatch)
        service_id = await _tool_capable_service(session)
        created = await agent_service.create_agent(session, A, _agent_body(service_id, tv.id, name="lister"))
        agent_id = created.agent.id

        def _row(items):
            return next(i for i in items if i.id == agent_id)

        assert _row(await _listed(lambda p: agent_service.list_agents(session, A, p))).latest_published_version is None
        await agent_service.publish_agent_version(session, A, agent_id, 1, None)
        await agent_service.create_agent_version(session, A, agent_id, AgentVersionCreate(from_version=1))
        row = _row(await _listed(lambda p: agent_service.list_agents(session, A, p)))
        assert (row.latest_published_version, row.model_service_id) == (1, service_id)
        assert agent_id not in {i.id for i in await _listed(lambda p: agent_service.list_agents(session, B, p))}

    async def test_tool_version_lifecycle(self, session, monkeypatch):
        _, tool, tv = await _published_server(session, monkeypatch)
        with pytest.raises(AppError) as exc:
            await tool_service.step_tool_version_status(session, A, tool.id, 1, "retired")
        assert exc.value.code == "INVALID_STATUS_TRANSITION"
        assert (await tool_service.step_tool_version_status(session, A, tool.id, 1, "deprecated")).status == "deprecated"
        assert (await tool_service.step_tool_version_status(session, A, tool.id, 1, "retired")).status == "retired"
        actions = (await session.execute(
            select(RegistryAudit.action).where(RegistryAudit.entity_id == tv.id)
        )).scalars().all()
        assert sorted(getattr(a, "value", a) for a in actions) == ["deprecate", "publish", "retire"]
        with pytest.raises(EntityNotFoundError):
            await tool_service.step_tool_version_status(session, B, tool.id, 1, "deprecated")

    async def test_agent_version_lifecycle_and_resolution(self, session, monkeypatch):
        _, _, tv = await _published_server(session, monkeypatch)
        service_id = await _tool_capable_service(session)
        created = await agent_service.create_agent(session, A, _agent_body(service_id, tv.id, name="lifecycle"))
        agent_id = created.agent.id
        await agent_service.publish_agent_version(session, A, agent_id, 1, None)

        deprecated = await agent_service.step_agent_version_status(session, A, agent_id, 1, "deprecated")
        assert deprecated.status == "deprecated"
        # Named explicitly a deprecated version still runs; without a version nothing is published.
        assert (await internal_service.resolve_agent(session, agent_id, TENANT_A, 1)).version == 1
        with pytest.raises(EntityNotFoundError):
            await internal_service.resolve_agent(session, agent_id, TENANT_A, None)

        assert (await agent_service.step_agent_version_status(session, A, agent_id, 1, "retired")).status == "retired"
        with pytest.raises(EntityNotFoundError):
            await internal_service.resolve_agent(session, agent_id, TENANT_A, 1)
        with pytest.raises(AppError) as exc:
            await agent_service.step_agent_version_status(session, A, agent_id, 1, "deprecated")
        assert exc.value.code == "INVALID_STATUS_TRANSITION"
