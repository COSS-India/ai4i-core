"""Live-DB tests for the tool and agent registry: the immutability triggers,
and the registry flows end to end through the real repositories (create →
publish → drift block → agent publish → internal resolution), including
cross-tenant 404s.

Runs against a Postgres migrated to a9e1c0d2b3f4 or later, inside a
transaction that is always rolled back (services' commits become savepoint
releases). Connection settings come from the environment, falling back to
the alembic .env (CORE_SERVICE_DB_*, then POSTGRES_*); the tests skip when
no database is reachable or the registry tables don't exist.
"""

import base64
import os
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core import service_credentials_crypto as crypto
from app.core.exceptions import AppError, EntityNotFoundError, ValidationError
from app.models.agent_registry.agent import RegistryAudit
from app.models.model_management.model import Model
from app.models.model_management.service import Service
from app.schemas.agent_registry.agent import AgentCreate, AgentVersionBody, AgentVersionCreate
from app.schemas.agent_registry.tool import (
    DiscoverResult,
    DiscoveredTool,
    ToolCredentialCreate,
    ToolServerCreate,
)
from app.services.agent_registry import agent_service, internal_service, tool_service
from app.services.agent_registry.paging import page_query
from app.services.agent_registry.scope import CallerScope

try:
    from dotenv import dotenv_values
except ImportError:
    dotenv_values = None

_ALEMBIC_ENV = (
    Path(__file__).resolve().parents[3]
    / "infrastructure" / "databases" / "migrations" / "postgres" / "alembic" / ".env"
)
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



async def _every(list_page, owner="all"):
    """Every item of a paged registry list, following next_cursor."""
    items, cursor = [], None
    while True:
        data = await list_page(page_query(200, owner, cursor, None))
        items.extend(data.items)
        cursor = data.next_cursor
        if cursor is None:
            return items


async def _in_savepoint(session, statement, params):
    """Run one statement in its own savepoint, so a failure doesn't end the test's transaction."""
    async with session.begin_nested():
        await session.execute(statement, params)


def _setting(env: dict, name: str):
    for key in (f"CORE_SERVICE_DB_{name}", f"POSTGRES_{name}"):
        value = os.environ.get(key) or env.get(key)
        if value:
            return value
    return None


def _url() -> str:
    env = dotenv_values(_ALEMBIC_ENV) if dotenv_values is not None and _ALEMBIC_ENV.exists() else {}
    parts = {n: _setting(env, n) for n in ("USER", "PASSWORD", "HOST", "PORT")}
    if not all(parts.values()):
        pytest.skip("no ai4iplatform_core DB settings (CORE_SERVICE_DB_* / POSTGRES_*)")
    database = os.environ.get("CORE_SERVICE_DB_NAME") or env.get("CORE_SERVICE_DB_NAME") or "ai4iplatform_core"
    return f"postgresql+asyncpg://{parts['USER']}:{parts['PASSWORD']}@{parts['HOST']}:{parts['PORT']}/{database}"


@pytest.fixture(autouse=True)
def _crypto_key():
    crypto.configure_key(base64.b64encode(os.urandom(32)).decode())
    yield
    crypto.configure_key(None)


@pytest_asyncio.fixture()
async def session():
    engine = create_async_engine(_url(), connect_args={"timeout": 5})
    try:
        conn = await engine.connect()
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"could not connect to ai4iplatform_core: {exc}")
    trans = await conn.begin()
    try:
        if await conn.scalar(text("SELECT to_regclass('agent_tool_bindings')")) is None:
            pytest.skip("registry tables don't exist; migrate the DB to a9e1c0d2b3f4 first")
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
    monkeypatch.setattr(tool_service.tool_gateway_client, "discover", mock)
    return mock


async def _tool_capable_service(session, *, supports_tools=True) -> str:
    suffix = uuid.uuid4().hex[:8]
    model_id = f"test-registry-model-{suffix}"
    session.add(Model(
        model_id=model_id, version="1", name=model_id, task={"type": "llm"}, languages=[], domain=[],
        inference_endpoint={}, submitter={}, training_dataset={}, supports_tools=supports_tools,
    ))
    service_id = f"test-registry-svc-{suffix}"
    session.add(Service(
        service_id=service_id, name=service_id, model_id=model_id, model_version="1",
        endpoint="https://llm.example", is_published=True,
    ))
    await session.flush()
    return service_id


async def _published_server(session, monkeypatch, scope=A, side_effect="read"):
    cred = await tool_service.create_credential(
        session, scope, ToolCredentialCreate(kind="api_key_header", header_name="X-Api-Key", secret=SECRET)
    )
    _gateway(monkeypatch, [_def(side_effect=side_effect)])
    server = await tool_service.create_server(
        session, scope,
        ToolServerCreate(name=f"in.acme.t{uuid.uuid4().hex[:8]}", source_type="mcp_remote",
                         endpoint_url="https://crm.example", credential_id=cred.id),
        http_client=None,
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
        av = await agent_service.publish_agent_version(session, A, created.agent.id, 1)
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
            http_client=None,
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
        result = await tool_service.refresh_server(session, A, server.id, http_client=None)
        assert [(b.name, b.reason) for b in result.blocked] == [("get_usage", "definition_changed")]
        assert [(n.name, n.version) for n in result.new_versions] == [("get_usage", 2)]

        audit = (await session.execute(
            select(RegistryAudit).where(RegistryAudit.entity_id == tool.id, RegistryAudit.action == "block")
        )).scalars().all()
        assert len(audit) == 1
        assert audit[0].after["reason"] == "definition_changed"

        # Refreshing again neither re-blocks nor duplicates the draft.
        again = await tool_service.refresh_server(session, A, server.id, http_client=None)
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

        published = await agent_service.publish_agent_version(session, A, agent_id, 1)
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
        await tool_service.refresh_server(session, A, server.id, http_client=None)
        with pytest.raises(ValidationError) as exc:
            await agent_service.publish_agent_version(session, A, created.agent.id, 1)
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
            await agent_service.publish_agent_version(session, A, created.agent.id, 1)
        assert exc.value.code == "WRITE_TOOL_APPROVAL_REQUIRED"
        ok = await agent_service.create_agent(session, A, _agent_body(service_id, tv.id, "never", name="writer"))
        assert (await agent_service.publish_agent_version(session, A, ok.agent.id, 1)).status == "published"

    async def test_tool_capability_flags(self, session):
        service_id = await _tool_capable_service(session, supports_tools=False)
        model_id = await session.scalar(text("SELECT model_id FROM mm_services WHERE service_id = :s"), {"s": service_id})
        admin = CallerScope(tenant_id=None, is_admin=True, can_write=True, user_id="admin")
        from app.schemas.agent_registry.tool import ToolCapabilityUpdate

        cache = AsyncMock()
        data = await tool_service.set_tool_capability(
            session, admin, model_id,
            ToolCapabilityUpdate(supports_tools=True, supports_parallel_tool_calls=True, tool_call_parser="gemma4"),
            cache,
        )
        assert data.supports_tools is True
        cache.invalidate_all_versions.assert_awaited_once_with(model_id)
        row = (await session.execute(
            text("SELECT supports_tools, supports_parallel_tool_calls, tool_call_parser FROM mm_models WHERE model_id = :m"),
            {"m": model_id},
        )).one()
        assert tuple(row) == (True, True, "gemma4")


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
            http_client=None,
        )
        get_usage = next(t for t in server.tools if t.name == "get_usage")
        await tool_service.publish_tool_version(session, A, get_usage.id, 1)
        _gateway(monkeypatch, [_def("set_flag", side_effect="write")])  # get_usage removed → blocked
        await tool_service.refresh_server(session, A, server.id, http_client=None)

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
            http_client=None,
        )
        global_tool = global_server.tools[0]
        global_tv = await tool_service.publish_tool_version(session, ADMIN, global_tool.id, 1)

        published = {v.id: v for v in await _every(lambda p: tool_service.list_bindable_versions(session, A, "published", p))}
        assert own_tv.id in published
        assert global_tv.id in published
        assert other_tv.id not in published
        own = published[own_tv.id]
        assert (own.tool_id, own.tool_name, own.side_effect, own.version) == (own_tool.id, "get_usage", "read", 1)
        assert published[global_tv.id].tenant_id is None
        assert published[global_tv.id].tool_server_name == global_server.name

        drafts = await _every(lambda p: tool_service.list_bindable_versions(session, A, "draft", p))
        assert own_tv.id not in {v.id for v in drafts}

    async def test_agent_list_latest_published_version(self, session, monkeypatch):
        _, _, tv = await _published_server(session, monkeypatch)
        service_id = await _tool_capable_service(session)
        created = await agent_service.create_agent(session, A, _agent_body(service_id, tv.id, name="lister"))
        agent_id = created.agent.id

        def _row(items):
            return next(i for i in items if i.id == agent_id)

        assert _row(await _every(lambda p: agent_service.list_agents(session, A, p))).latest_published_version is None
        await agent_service.publish_agent_version(session, A, agent_id, 1)
        await agent_service.create_agent_version(session, A, agent_id, AgentVersionCreate(from_version=1))
        row = _row(await _every(lambda p: agent_service.list_agents(session, A, p)))
        assert (row.latest_published_version, row.model_service_id) == (1, service_id)
        assert agent_id not in {i.id for i in await _every(lambda p: agent_service.list_agents(session, B, p))}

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
        await agent_service.publish_agent_version(session, A, agent_id, 1)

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
