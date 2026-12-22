"""Live-DB tests for sharing tools, agents and skills between tenants
(visibility): discovery, use, unsharing, ownership of writes, the stored
credential rule, and the paged lists.

Same database and rollback rules as test_agent_registry_db.py; skipped when
the DB isn't migrated to f3b8a1c6d2e7 (visibility) or later.
"""

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select, text

from app.core.exceptions import AppError, EntityNotFoundError, InsufficientPermissionsError, ValidationError
from app.models.agent_registry.agent import RegistryAudit
from app.repositories.agent_registry.visibility import ListQuery, Owner
from app.schemas.agent_registry.agent import AgentCreate, AgentStatusUpdate, AgentVersionBody, AgentVersionCreate
from app.schemas.agent_registry.sharing import VisibilityUpdate
from app.schemas.agent_registry.tool import ToolCredentialCreate, ToolServerCreate, ToolServerUpdate
from app.services.agent_registry import agent_service, internal_service, skill_service, tool_service
from app.services.agent_registry.listing import list_query
from app.services.agent_registry.scope import CallerScope
from tests.test_agent_registry_db import (  # noqa: F401  (fixtures and helpers)
    SPEC,
    A,
    B,
    TENANT_A,
    TENANT_B,
    _crypto_key,
    _def,
    _listed,
    _gateway,
    _published_server,
    _tool_capable_service,
    session,
)
from tests.test_skill_registry_db import published_skill, skill_input

A_READER = CallerScope(tenant_id=TENANT_A, is_admin=False, can_write=False, user_id="reader-a")
PUBLIC = VisibilityUpdate(visibility="public")
PRIVATE = VisibilityUpdate(visibility="private")
PRIVATE_CONFIRMED = VisibilityUpdate(visibility="private", confirm=True)


@pytest_asyncio.fixture()
async def db(session):
    if await session.scalar(
        text("SELECT 1 FROM information_schema.columns WHERE table_name = 'tools' AND column_name = 'visibility'")
    ) is None:
        pytest.skip("no visibility column; migrate the DB to f3b8a1c6d2e7 first")
    return session


async def open_server(db, monkeypatch, scope=A, names=("get_usage",), endpoint_url="https://open.example"):
    """A server without a stored credential, every tool's v1 published."""
    _gateway(monkeypatch, [_def(name) for name in names])
    server = await tool_service.create_server(
        db, scope,
        ToolServerCreate(name=f"in.open.t{uuid.uuid4().hex[:8]}", source_type="mcp_remote",
                         endpoint_url=endpoint_url),
        http_client=None,
    )
    versions = [await tool_service.publish_tool_version(db, scope, t.id, 1) for t in server.tools]
    return server, server.tools, versions


def agent_body(service_id, tv_id, name, exposed="get_usage"):
    return AgentCreate.model_validate({
        "name": name, "model_service_id": service_id, "spec": SPEC,
        "bindings": [{"tool_version_id": str(tv_id), "exposed_name": exposed}],
    })


async def published_agent(db, scope, tv_id, name=None):
    service_id = await _tool_capable_service(db)
    created = await agent_service.create_agent(db, scope, agent_body(service_id, tv_id, name or f"a-{uuid.uuid4().hex[:8]}"))
    version = await agent_service.publish_agent_version(db, scope, created.agent.id, 1)
    return created.agent, version, service_id


def ids(items):
    return {item.id for item in items}


async def code_of(awaitable) -> str:
    with pytest.raises(AppError) as exc:
        await awaitable
    return exc.value.code


# ── default: private ────────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestPrivateByDefault:
    async def test_new_tool_agent_and_skill_are_private_and_hidden(self, db, monkeypatch):
        _, (tool,), (tv,) = await open_server(db, monkeypatch)
        agent, _, _ = await published_agent(db, A, tv.id)
        skill = await published_skill(db, A, name=f"s-{uuid.uuid4().hex[:8]}")
        assert (tool.visibility, agent.visibility, skill.visibility) == ("private", "private", "private")

        assert tool.id not in ids(await _listed(lambda p: tool_service.list_tools(db, B, p)))
        assert agent.id not in ids(await _listed(lambda p: agent_service.list_agents(db, B, p)))
        assert skill.id not in ids(await _listed(lambda p: skill_service.list_skills(db, B, None, p)))
        with pytest.raises(EntityNotFoundError):
            await tool_service.list_tool_versions(db, B, tool.id)
        with pytest.raises(EntityNotFoundError):
            await agent_service.get_agent(db, B, agent.id)
        with pytest.raises(EntityNotFoundError):
            await skill_service.get_skill(db, B, skill.id)
        service_id = await _tool_capable_service(db)
        with pytest.raises(EntityNotFoundError):
            await agent_service.create_agent(db, B, agent_body(service_id, tv.id, "b-uses-private"))
        with pytest.raises(EntityNotFoundError):
            await internal_service.resolve_agent(db, agent.id, TENANT_B, None)


# ── tools ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestSharedTools:
    async def test_public_tool_is_listed_with_its_server_and_bindable_by_another_tenant(self, db, monkeypatch):
        server, (tool,), (tv,) = await open_server(db, monkeypatch)
        assert (await tool_service.set_tool_visibility(db, A, tool.id, PUBLIC)).visibility == "public"

        shared = {i.id: i for i in await _listed(lambda p: tool_service.list_tools(db, B, p), owner="shared")}
        item = shared[tool.id]
        assert (item.owned, item.visibility, item.latest_published_version) == (False, "public", 1)
        assert (item.tool_server.name, item.tool_server.endpoint_url) == (server.name, "https://open.example")
        assert item.credential_attached is None
        assert tool.id not in ids(await _listed(lambda p: tool_service.list_tools(db, B, p), owner="mine"))
        own = {i.id: i for i in await _listed(lambda p: tool_service.list_tools(db, A, p), owner="mine")}
        assert (own[tool.id].owned, own[tool.id].credential_attached) == (True, False)

        agent, version, _ = await published_agent(db, B, tv.id)
        binding = await internal_service.resolve_bound_tool(db, version.id, "get_usage", TENANT_B)
        assert binding.tool_id == tool.id
        assert binding.credential is None

    async def test_another_tenant_sees_published_versions_only(self, db, monkeypatch):
        _, (tool,), _ = await open_server(db, monkeypatch)
        await tool_service.set_tool_visibility(db, A, tool.id, PUBLIC)
        await db.execute(
            text("INSERT INTO tool_versions (id, tool_id, version, upstream_name, description, input_schema,"
                 " side_effect, definition_hash, status) SELECT gen_random_uuid(), tool_id, 2, upstream_name,"
                 " 'next', input_schema, side_effect, repeat('b', 64), 'draft' FROM tool_versions"
                 " WHERE tool_id = :id AND version = 1"),
            {"id": tool.id},
        )
        assert [v.version for v in await tool_service.list_tool_versions(db, B, tool.id)] == [1]
        assert [v.version for v in await tool_service.list_tool_versions(db, A, tool.id)] == [1, 2]
        bindable = await _listed(lambda p: tool_service.list_bindable_versions(db, B, None, p), owner="shared")
        assert {(v.tool_id, v.version) for v in bindable if v.tool_id == tool.id} == {(tool.id, 1)}

    async def test_making_public_needs_a_published_version(self, db, monkeypatch):
        _gateway(monkeypatch, [_def()])
        server = await tool_service.create_server(
            db, A,
            ToolServerCreate(name=f"in.open.d{uuid.uuid4().hex[:8]}", source_type="mcp_remote",
                             endpoint_url="https://open.example"),
            http_client=None,
        )
        assert await code_of(tool_service.set_tool_visibility(db, A, server.tools[0].id, PUBLIC)) == "NOT_PUBLISHED"

    async def test_server_detail_shows_which_tools_can_be_shared(self, db, monkeypatch):
        # The server page disables the switch for a tool with no published version.
        server, (tool,), _ = await open_server(db, monkeypatch)
        assert (await tool_service.get_server(db, A, server.id)).tools[0].latest_published_version == 1
        await tool_service.step_tool_version_status(db, A, tool.id, 1, "deprecated")
        assert (await tool_service.get_server(db, A, server.id)).tools[0].latest_published_version is None

    async def test_a_tool_with_only_deprecated_versions_cannot_be_made_public(self, db, monkeypatch):
        _, (tool,), _ = await open_server(db, monkeypatch)
        await tool_service.step_tool_version_status(db, A, tool.id, 1, "deprecated")
        assert await code_of(tool_service.set_tool_visibility(db, A, tool.id, PUBLIC)) == "NOT_PUBLISHED"

    async def test_a_tool_with_a_stored_credential_cannot_be_public(self, db, monkeypatch):
        _, tool, _ = await _published_server(db, monkeypatch)
        code = await code_of(tool_service.set_tool_visibility(db, A, tool.id, PUBLIC))
        assert code == "CREDENTIAL_NOT_SHAREABLE"

    async def test_a_credential_cannot_be_attached_while_tools_are_public(self, db, monkeypatch):
        server, (tool,), _ = await open_server(db, monkeypatch)
        await tool_service.set_tool_visibility(db, A, tool.id, PUBLIC)
        cred_server, _, _ = await _published_server(db, monkeypatch)
        update = ToolServerUpdate(credential_id=cred_server.credential_id)
        assert await code_of(tool_service.update_server(db, A, server.id, update)) == "PUBLIC_TOOLS_ON_SERVER"

    async def test_only_the_owners_admins_change_it(self, db, monkeypatch):
        _, (tool,), _ = await open_server(db, monkeypatch)
        with pytest.raises(InsufficientPermissionsError):
            await tool_service.set_tool_visibility(db, A_READER, tool.id, PUBLIC)
        await tool_service.set_tool_visibility(db, A, tool.id, PUBLIC)
        # Public to B for reading, still A's for every write.
        with pytest.raises(EntityNotFoundError):
            await tool_service.set_tool_visibility(db, B, tool.id, PRIVATE_CONFIRMED)
        with pytest.raises(EntityNotFoundError):
            await tool_service.publish_tool_version(db, B, tool.id, 1)
        with pytest.raises(EntityNotFoundError):
            await tool_service.step_tool_version_status(db, B, tool.id, 1, "deprecated")

    async def test_unsharing_warns_then_refuses_other_tenants_calls(self, db, monkeypatch):
        _, (tool,), (tv,) = await open_server(db, monkeypatch)
        await tool_service.set_tool_visibility(db, A, tool.id, PUBLIC)
        _, version, service_id = await published_agent(db, B, tv.id)

        with pytest.raises(AppError) as warned:
            await tool_service.set_tool_visibility(db, A, tool.id, PRIVATE)
        assert warned.value.code == "CONFIRMATION_REQUIRED"
        assert "1 agent version of 1 other institution uses it" in warned.value.message
        assert (await tool_service.get_server(db, A, tool.tool_server_id)).tools[0].visibility == "public"

        b_agent_id = (await agent_service.get_agent(db, B, version.agent_id)).id
        assert [t.exposed_name for t in (await internal_service.resolve_agent(db, b_agent_id, TENANT_B, None)).tools] == [
            "get_usage"
        ]
        await tool_service.set_tool_visibility(db, A, tool.id, PRIVATE_CONFIRMED)
        assert await code_of(internal_service.resolve_bound_tool(db, version.id, "get_usage", TENANT_B)) == (
            "TOOL_NOT_SHARED"
        )
        # The run isn't offered the tool any more either.
        assert (await internal_service.resolve_agent(db, b_agent_id, TENANT_B, None)).tools == []
        assert tool.id not in ids(await _listed(lambda p: tool_service.list_tools(db, B, p)))
        draft = AgentVersionBody.model_validate({
            "model_service_id": service_id, "spec": SPEC,
            "bindings": [{"tool_version_id": str(tv.id), "exposed_name": "get_usage"}],
        })
        with pytest.raises(EntityNotFoundError):
            await agent_service.create_agent(
                db, B, AgentCreate.model_validate({**draft.model_dump(mode="json"), "name": "b-again"})
            )

    async def test_unsharing_with_no_users_still_asks_to_confirm(self, db, monkeypatch):
        _, (tool,), _ = await open_server(db, monkeypatch)
        await tool_service.set_tool_visibility(db, A, tool.id, PUBLIC)
        with pytest.raises(AppError) as warned:
            await tool_service.set_tool_visibility(db, A, tool.id, PRIVATE)
        assert "no longer find or use it" in warned.value.message

    async def test_setting_the_same_value_is_a_no_op_and_changes_are_audited(self, db, monkeypatch):
        _, (tool,), _ = await open_server(db, monkeypatch)
        await tool_service.set_tool_visibility(db, A, tool.id, PRIVATE)
        await tool_service.set_tool_visibility(db, A, tool.id, PUBLIC)
        await tool_service.set_tool_visibility(db, A, tool.id, PUBLIC)
        rows = (await db.execute(
            select(RegistryAudit.before, RegistryAudit.after)
            .where(RegistryAudit.entity_id == tool.id, RegistryAudit.action == "update")
        )).all()
        assert rows == [({"visibility": "private"}, {"visibility": "public"})]

    async def test_a_global_tool_has_no_visibility_to_change(self, db, monkeypatch):
        admin = CallerScope(tenant_id=TENANT_A, is_admin=True, can_write=True, user_id="admin")
        _gateway(monkeypatch, [_def()])
        server = await tool_service.create_server(
            db, admin,
            ToolServerCreate.model_validate({"name": f"in.platform.g{uuid.uuid4().hex[:8]}", "source_type": "mcp_remote",
                                             "endpoint_url": "https://g.example", "global": True}),
            http_client=None,
        )
        code = await code_of(tool_service.set_tool_visibility(db, admin, server.tools[0].id, PUBLIC))
        assert code == "VISIBILITY_NOT_APPLICABLE"


# ── agents ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestSharedAgents:
    async def test_public_agent_runs_for_another_tenant_with_its_owners_tools(self, db, monkeypatch):
        _, _, (tv,) = await open_server(db, monkeypatch)  # A's tool stays private
        agent, version, _ = await published_agent(db, A, tv.id)
        await agent_service.set_agent_visibility(db, A, agent.id, PUBLIC)

        listed = {i.id: i for i in await _listed(lambda p: agent_service.list_agents(db, B, p), owner="shared")}
        assert listed[agent.id].owned is False
        detail = await agent_service.get_agent(db, B, agent.id)
        assert (detail.owned, [v.version for v in detail.versions]) == (False, [1])
        assert (await agent_service.get_agent_version(db, B, agent.id, 1)).spec is None
        assert (await agent_service.get_agent_version(db, A, agent.id, 1)).spec is not None

        resolved = await internal_service.resolve_agent(db, agent.id, TENANT_B, None)
        assert resolved.tenant_id == TENANT_A
        binding = await internal_service.resolve_bound_tool(db, version.id, "get_usage", TENANT_B)
        assert binding.credential is None

        with pytest.raises(EntityNotFoundError):
            await agent_service.update_agent_status(db, B, agent.id, AgentStatusUpdate(status="suspended"), None)
        with pytest.raises(EntityNotFoundError):
            await agent_service.create_agent_version(db, B, agent.id, AgentVersionCreate(from_version=1))

    async def test_unsharing_an_agent_asks_to_confirm_then_hides_it(self, db, monkeypatch):
        _, _, (tv,) = await open_server(db, monkeypatch)
        agent, _, _ = await published_agent(db, A, tv.id)
        await agent_service.set_agent_visibility(db, A, agent.id, PUBLIC)
        assert await code_of(agent_service.set_agent_visibility(db, A, agent.id, PRIVATE)) == "CONFIRMATION_REQUIRED"
        await agent_service.set_agent_visibility(db, A, agent.id, PRIVATE_CONFIRMED)
        with pytest.raises(EntityNotFoundError):
            await internal_service.resolve_agent(db, agent.id, TENANT_B, None)
        with pytest.raises(EntityNotFoundError):
            await agent_service.get_agent(db, B, agent.id)

    async def test_an_agent_with_a_credentialed_tool_cannot_be_public(self, db, monkeypatch):
        _, _, tv = await _published_server(db, monkeypatch)
        agent, _, _ = await published_agent(db, A, tv.id)
        assert await code_of(agent_service.set_agent_visibility(db, A, agent.id, PUBLIC)) == "CREDENTIAL_NOT_SHAREABLE"

    async def test_a_credential_is_never_used_for_another_tenant(self, db, monkeypatch):
        """Defense in depth: even if a public agent ends up bound to a
        credentialed tool (here forced in SQL), the call is refused."""
        _, _, tv = await _published_server(db, monkeypatch)
        agent, version, _ = await published_agent(db, A, tv.id)
        await db.execute(text("UPDATE agents SET visibility = 'public' WHERE id = :id"), {"id": agent.id})
        assert await code_of(internal_service.resolve_bound_tool(db, version.id, "get_usage", TENANT_B)) == (
            "TOOL_NOT_SHARED"
        )
        own = await internal_service.resolve_bound_tool(db, version.id, "get_usage", TENANT_A)
        assert own.credential is not None

    async def test_publishing_a_public_agent_with_a_credentialed_tool_fails(self, db, monkeypatch):
        _, _, (open_tv,) = await open_server(db, monkeypatch)
        _, _, cred_tv = await _published_server(db, monkeypatch)
        agent, _, service_id = await published_agent(db, A, open_tv.id)
        await agent_service.set_agent_visibility(db, A, agent.id, PUBLIC)
        await agent_service.create_agent_version(db, A, agent.id, AgentVersionCreate(from_version=1))
        await agent_service.update_agent_version(db, A, agent.id, 2, AgentVersionBody.model_validate({
            "model_service_id": service_id, "spec": SPEC,
            "bindings": [{"tool_version_id": str(cred_tv.id), "exposed_name": "get_usage"}],
        }))
        with pytest.raises(ValidationError) as exc:
            await agent_service.publish_agent_version(db, A, agent.id, 2)
        assert exc.value.code == "CREDENTIAL_NOT_SHAREABLE"

    async def test_another_tenant_sees_tool_and_skill_names_only(self, db, monkeypatch):
        _, _, (tv,) = await open_server(db, monkeypatch)
        skill = await published_skill(db, A, name=f"s-{uuid.uuid4().hex[:8]}")
        service_id = await _tool_capable_service(db)
        created = await agent_service.create_agent(db, A, AgentCreate.model_validate({
            "name": f"a-{uuid.uuid4().hex[:8]}", "model_service_id": service_id, "spec": SPEC,
            "bindings": [{"tool_version_id": str(tv.id), "exposed_name": "get_usage", "arg_constraints": {"month": "2026-01"}}],
            "skills": [{"skill_id": str(skill.id)}],
        }))
        await agent_service.publish_agent_version(db, A, created.agent.id, 1)
        await agent_service.set_agent_visibility(db, A, created.agent.id, PUBLIC)

        theirs = await agent_service.get_agent_version(db, B, created.agent.id, 1)
        (binding,) = theirs.bindings
        (bound_skill,) = theirs.skills
        assert (binding.exposed_name, binding.tool_version_id, binding.arg_constraints) == ("get_usage", None, None)
        assert (bound_skill.name, bound_skill.skill_id, bound_skill.skill_version_id) == (skill.name, None, None)
        mine = await agent_service.get_agent_version(db, A, created.agent.id, 1)
        assert mine.bindings[0].tool_version_id == tv.id and mine.bindings[0].arg_constraints == {"month": "2026-01"}

    async def test_another_tenant_cannot_publish_or_retire_a_public_agent(self, db, monkeypatch):
        _, _, (tv,) = await open_server(db, monkeypatch)
        agent, _, _ = await published_agent(db, A, tv.id)
        await agent_service.set_agent_visibility(db, A, agent.id, PUBLIC)
        for write in (
            agent_service.publish_agent_version(db, B, agent.id, 1),
            agent_service.step_agent_version_status(db, B, agent.id, 1, "deprecated"),
            agent_service.set_agent_visibility(db, B, agent.id, PRIVATE_CONFIRMED),
        ):
            with pytest.raises(EntityNotFoundError):
                await write

    async def test_a_suspended_public_agent_is_hidden_from_other_tenants(self, db, monkeypatch):
        _, _, (tv,) = await open_server(db, monkeypatch)
        agent, _, _ = await published_agent(db, A, tv.id)
        await agent_service.set_agent_visibility(db, A, agent.id, PUBLIC)
        await db.execute(text("UPDATE agents SET status = 'suspended' WHERE id = :id"), {"id": agent.id})
        assert agent.id not in ids(await _listed(lambda p: agent_service.list_agents(db, B, p), owner="shared"))
        with pytest.raises(EntityNotFoundError):
            await agent_service.get_agent(db, B, agent.id)

    async def test_a_public_agent_may_use_a_global_credentialed_tool(self, db, monkeypatch):
        """A global tool's credential is the platform's: it serves every tenant already."""
        admin = CallerScope(tenant_id=TENANT_A, is_admin=True, can_write=True, user_id="admin")
        cred = await tool_service.create_credential(db, admin, ToolCredentialCreate.model_validate(
            {"kind": "bearer", "secret": "platform-secret", "global": True}))
        _gateway(monkeypatch, [_def()])
        server = await tool_service.create_server(db, admin, ToolServerCreate.model_validate(
            {"name": f"in.platform.c{uuid.uuid4().hex[:8]}", "source_type": "mcp_remote",
             "endpoint_url": "https://g.example", "credential_id": str(cred.id), "global": True}), http_client=None)
        tv = await tool_service.publish_tool_version(db, admin, server.tools[0].id, 1)
        agent, version, _ = await published_agent(db, A, tv.id)
        await agent_service.set_agent_visibility(db, A, agent.id, PUBLIC)
        binding = await internal_service.resolve_bound_tool(db, version.id, "get_usage", TENANT_B)
        assert binding.credential is not None


# ── skills ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestSharedSkills:
    async def test_public_skill_binds_and_resolves_until_unshared(self, db, monkeypatch):
        skill = await published_skill(db, A, name=f"s-{uuid.uuid4().hex[:8]}")
        await skill_service.set_skill_visibility(db, A, skill.id, PUBLIC)
        assert skill.id in ids(await _listed(lambda p: skill_service.list_skills(db, B, None, p), owner="shared"))

        service_id = await _tool_capable_service(db)
        created = await agent_service.create_agent(db, B, AgentCreate.model_validate({
            "name": f"b-{uuid.uuid4().hex[:8]}", "model_service_id": service_id, "spec": SPEC,
            "skills": [{"skill_id": str(skill.id)}],
        }))
        await agent_service.publish_agent_version(db, B, created.agent.id, 1)
        resolved = await internal_service.resolve_agent(db, created.agent.id, TENANT_B, None)
        assert [s.name for s in resolved.skills] == [skill.name]

        with pytest.raises(AppError) as warned:
            await skill_service.set_skill_visibility(db, A, skill.id, PRIVATE)
        assert "1 agent version of 1 other institution uses it" in warned.value.message
        await skill_service.set_skill_visibility(db, A, skill.id, PRIVATE_CONFIRMED)
        assert (await internal_service.resolve_agent(db, created.agent.id, TENANT_B, None)).skills == []

    async def test_another_tenant_cannot_change_a_public_skill(self, db):
        skill = await published_skill(db, A, name=f"s-{uuid.uuid4().hex[:8]}")
        await skill_service.set_skill_visibility(db, A, skill.id, PUBLIC)
        await skill_service.get_skill(db, B, skill.id)  # readable
        for write in (
            skill_service.set_skill_visibility(db, B, skill.id, PRIVATE_CONFIRMED),
            skill_service.publish_skill_version(db, B, skill.id, 1),
            skill_service.deprecate_skill_version(db, B, skill.id, 1),
            skill_service.delete_skill(db, B, skill.id, False),
            skill_service.add_skill_version(db, B, skill.id, skill_input(name=skill.name)),
        ):
            with pytest.raises(EntityNotFoundError):
                await write

    async def test_the_owner_retires_a_skill_others_used_after_making_it_private(self, db):
        skill = await published_skill(db, A, name=f"s-{uuid.uuid4().hex[:8]}")
        await skill_service.set_skill_visibility(db, A, skill.id, PUBLIC)
        service_id = await _tool_capable_service(db)
        created = await agent_service.create_agent(db, B, AgentCreate.model_validate({
            "name": f"b-{uuid.uuid4().hex[:8]}", "model_service_id": service_id, "spec": SPEC,
            "skills": [{"skill_id": str(skill.id)}],
        }))
        await agent_service.publish_agent_version(db, B, created.agent.id, 1)

        assert await code_of(skill_service.delete_skill(db, A, skill.id, False)) == "SKILL_SHARED"
        await skill_service.set_skill_visibility(db, A, skill.id, PRIVATE_CONFIRMED)
        # B's agent version no longer counts: A couldn't retire it anyway.
        assert (await skill_service.delete_skill(db, A, skill.id, False)).status == "retired"

    async def test_the_owners_own_agents_still_block_retiring(self, db):
        skill = await published_skill(db, A, name=f"s-{uuid.uuid4().hex[:8]}")
        service_id = await _tool_capable_service(db)
        created = await agent_service.create_agent(db, A, AgentCreate.model_validate({
            "name": f"a-{uuid.uuid4().hex[:8]}", "model_service_id": service_id, "spec": SPEC,
            "skills": [{"skill_id": str(skill.id)}],
        }))
        await agent_service.publish_agent_version(db, A, created.agent.id, 1)
        assert await code_of(skill_service.delete_skill(db, A, skill.id, False)) == "SKILL_IN_USE"

    async def test_making_a_skill_public_needs_a_published_version(self, db):
        created = await skill_service.create_skill(db, A, skill_input(name=f"s-{uuid.uuid4().hex[:8]}"), False)
        assert await code_of(skill_service.set_skill_visibility(db, A, created.skill.id, PUBLIC)) == "NOT_PUBLISHED"


# ── adopter admin: every tenant's items, read-only ──────────────────────────

ADMIN_X = CallerScope(tenant_id=990399, is_admin=True, can_write=True, user_id="adopter-admin")


@pytest.mark.asyncio
class TestAdopterAdminView:
    async def test_admin_lists_every_tenants_items_private_ones_included(self, db, monkeypatch):
        prefix = f"ad{uuid.uuid4().hex[:6]}"
        _, (a_tool,), (a_tv,) = await open_server(db, monkeypatch, A, (f"{prefix}_a",))
        _, (b_tool,), _ = await open_server(db, monkeypatch, B, (f"{prefix}_b",))
        agent, _, _ = await published_agent(db, A, a_tv.id, name=f"{prefix}-agent")
        skill = await published_skill(db, B, name=f"{prefix}-skill")

        tools = [t for t in await _listed(lambda q: tool_service.list_tools(db, ADMIN_X, q), "every")
                 if t.name.startswith(prefix)]
        assert [(t.name, t.visibility, t.owned) for t in tools] == [
            (f"{prefix}_a", "private", False), (f"{prefix}_b", "private", False)
        ]
        agents = await _listed(lambda q: agent_service.list_agents(db, ADMIN_X, q), "every")
        assert [a.id for a in agents if a.name.startswith(prefix)] == [agent.id]
        skills = await _listed(lambda q: skill_service.list_skills(db, ADMIN_X, None, q), "every")
        assert [s.id for s in skills if s.name.startswith(prefix)] == [skill.id]

        only_b = (await tool_service.list_tools(db, ADMIN_X, list_query("every", TENANT_B))).items
        assert {t.tenant_id for t in only_b} == {TENANT_B}
        assert b_tool.id in ids(only_b) and a_tool.id not in ids(only_b)
        # A tenant admin still sees only its own and what is shared.
        assert a_tool.id not in ids(await _listed(lambda p: tool_service.list_tools(db, B, p)))

    async def test_only_admin_may_list_every_tenant(self, db):
        with pytest.raises(InsufficientPermissionsError):
            await tool_service.list_tools(db, A, list_query("every"))
        with pytest.raises(InsufficientPermissionsError):
            await agent_service.list_agents(db, A, list_query("every"))
        with pytest.raises(InsufficientPermissionsError):
            await skill_service.list_skills(db, A, None, list_query("every"))

    async def test_tenant_filter_needs_owner_every_and_bindable_refuses_listed(self, db):
        with pytest.raises(ValidationError):
            list_query("all", TENANT_A)
        with pytest.raises(ValidationError):
            await tool_service.list_bindable_versions(db, ADMIN_X, None, list_query("every"))

    async def test_a_key_in_the_server_url_is_shown_only_to_the_owner(self, db, monkeypatch):
        url = "https://svc:secret@open.example/mcp?api_key=k"
        server, (tool,), _ = await open_server(db, monkeypatch, endpoint_url=url)
        await tool_service.set_tool_visibility(db, A, tool.id, PUBLIC)

        def server_url(items):
            return {i.id: i for i in items}[tool.id].tool_server.endpoint_url

        assert server_url(await _listed(lambda p: tool_service.list_tools(db, B, p), owner="shared")) == (
            "https://open.example/mcp"
        )
        assert server_url(await _listed(lambda p: tool_service.list_tools(db, A, p), owner="mine")) == url
        assert (await tool_service.get_server(db, ADMIN_X, server.id)).endpoint_url == "https://open.example/mcp"
        assert (await tool_service.get_server(db, A, server.id)).endpoint_url == url

    async def test_admin_opens_private_items_in_full_but_cannot_change_or_run_them(self, db, monkeypatch):
        _, (tool,), (tv,) = await open_server(db, monkeypatch, A)
        agent, _, _ = await published_agent(db, A, tv.id)
        skill = await published_skill(db, A, name=f"s-{uuid.uuid4().hex[:8]}")

        version = await agent_service.get_agent_version(db, ADMIN_X, agent.id, 1)
        assert version.spec is not None and version.bindings[0].tool_version_id == tv.id
        assert (await agent_service.get_agent(db, ADMIN_X, agent.id)).owned is False
        assert [v.version for v in await tool_service.list_tool_versions(db, ADMIN_X, tool.id)] == [1]
        assert (await skill_service.get_skill(db, ADMIN_X, skill.id)).owned is False
        server = await tool_service.get_server(db, ADMIN_X, tool.tool_server_id)
        assert server.id == tool.tool_server_id and server.owned is False
        assert (await tool_service.get_server(db, A, tool.tool_server_id)).owned is True

        for write in (
            agent_service.set_agent_visibility(db, ADMIN_X, agent.id, PUBLIC),
            agent_service.update_agent_status(db, ADMIN_X, agent.id, AgentStatusUpdate(status="suspended"), None),
            tool_service.set_tool_visibility(db, ADMIN_X, tool.id, PUBLIC),
            tool_service.publish_tool_version(db, ADMIN_X, tool.id, 1),
            skill_service.set_skill_visibility(db, ADMIN_X, skill.id, PUBLIC),
            skill_service.delete_skill(db, ADMIN_X, skill.id, False),
        ):
            with pytest.raises(EntityNotFoundError):
                await write
        # Runs are the agent's tenant's, or any tenant's once it is public; not the admin's.
        with pytest.raises(EntityNotFoundError):
            await internal_service.resolve_agent(db, agent.id, ADMIN_X.tenant_id, None)


@pytest.mark.asyncio
class TestListLimit:
    """A list stopped at REGISTRY_LIST_LIMIT says so (``truncated``)."""

    async def test_every_list_reports_when_it_stops_at_the_limit(self, db, monkeypatch):
        _, _tools, (tv, _) = await open_server(db, monkeypatch, names=("get_usage", "get_plan"))
        for _ in range(2):
            await published_agent(db, A, tv.id)
            await published_skill(db, A, name=f"s-{uuid.uuid4().hex[:8]}")
        lists = {
            "tools": lambda q: tool_service.list_tools(db, A, q),
            "bindable versions": lambda q: tool_service.list_bindable_versions(db, A, None, q),
            "agents": lambda q: agent_service.list_agents(db, A, q),
            "skills": lambda q: skill_service.list_skills(db, A, None, q),
        }
        for name, list_fn in lists.items():
            cut = await list_fn(ListQuery(limit=1, owner=Owner.MINE))
            assert (len(cut.items), cut.truncated) == (1, True), name
            whole = await list_fn(ListQuery(limit=1000, owner=Owner.MINE))
            assert len(whole.items) >= 2 and whole.truncated is False, name
