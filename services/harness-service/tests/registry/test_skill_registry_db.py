"""Live-DB tests for skills: the immutability triggers and constraints, and
the skill and agent flows end to end through the real repositories (create →
publish → bind → pin at publish → internal resolution), including
cross-tenant 404s and global skills.

Same setup as test_agent_registry_db.py (rolled-back transaction, skipped
when no database is reachable), but the database must also be migrated to
d7a3c9e5b1f8 or later: the tests skip when the skills tables don't exist.
"""

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from ai4i_core.exceptions import (
    AppError,
    DuplicateEntityError,
    EntityNotFoundError,
    InsufficientPermissionsError,
    ValidationError,
)
from app.registry.schemas.agent import AgentCreate, AgentVersionBody, AgentVersionCreate
from app.registry.services import agent_service, resolve as internal_service, skill_service
from app.registry.services.scope import CallerScope
from app.registry.services.skill_parser import build_skill
from app.registry.schemas.agent import AgentTestBody
from app.registry.schemas.tool import ReviewBody
from tests.registry.support import (
    ADMIN,
    SPEC,
    A,
    B,
    TENANT_A,
    TENANT_B,
    listed as _listed,
    model_service,
    published_server,
)

MAX = 20 * 1024


async def _publish(db, agent_id, version=1, scope=A, executor=None):
    """Test the agent version (its tools, if any) and approve it."""
    await agent_service.test_agent_version(db, scope, agent_id, version, AgentTestBody(), executor)
    return await agent_service.review_agent_version(db, scope, agent_id, version, ReviewBody(decision="approve"))


async def _in_savepoint(session, statement, params):
    """Run one statement in its own savepoint, so a failure doesn't end the test's transaction."""
    async with session.begin_nested():
        await session.execute(statement, params)


@pytest_asyncio.fixture()
async def db(session):
    if await session.scalar(text("SELECT to_regclass('skills')")) is None:
        pytest.skip("skills tables don't exist; migrate the DB to d7a3c9e5b1f8 first")
    return session



def skill_input(name="invoice-summary", description="Summarise an invoice.", content="Read the invoice."):
    return build_skill(name, description, content, max_content_bytes=MAX)


async def published_skill(db, scope=A, name="invoice-summary", content="Read the invoice.", is_global=False):
    created = await skill_service.create_skill(db, scope, skill_input(name, content=content), is_global, "private")
    await skill_service.publish_skill_version(db, scope, created.skill.id, 1)
    return created.skill


def agent_body(service_id, skills, name="skilled-agent", bindings=()):
    return AgentCreate.model_validate({
        "name": name, "model_service_id": service_id, "spec": SPEC,
        "bindings": list(bindings), "skills": [{"skill_id": str(s), **({"version": v} if v else {})} for s, v in skills],
    })


async def agent_with(db, skills, scope=A, name="skilled-agent"):
    service_id = await model_service(db)
    return await agent_service.create_agent(db, scope, agent_body(service_id, skills, name)), service_id


# ── triggers and constraints ────────────────────────────────────────────────


@pytest.mark.asyncio
class TestSkillTriggers:
    async def test_published_skill_version_rejects_content_updates(self, db):
        skill = await published_skill(db)
        v = (await skill_service.get_skill(db, A, skill.id)).versions[0]
        for column in ("content", "description", "content_hash"):
            statement = text(f"UPDATE skill_versions SET {column} = 'x' WHERE id = :id")
            with pytest.raises(DBAPIError, match="only the status steps"):
                await _in_savepoint(db, statement, {"id": v.id})

    async def test_draft_skill_version_is_editable_and_deletable(self, db):
        created = await skill_service.create_skill(db, A, skill_input(), False, "private")
        vid = created.version.id
        async with db.begin_nested():
            await db.execute(text("UPDATE skill_versions SET content = 'edited' WHERE id = :id"), {"id": vid})
            await db.execute(text("DELETE FROM skill_versions WHERE id = :id"), {"id": vid})

    async def test_published_skill_version_cannot_be_deleted(self, db):
        skill = await published_skill(db)
        statement = text("DELETE FROM skill_versions WHERE skill_id = :id")
        with pytest.raises(DBAPIError, match="only draft versions can be deleted"):
            await _in_savepoint(db, statement, {"id": skill.id})

    async def test_status_steps_published_deprecated_retired(self, db):
        skill = await published_skill(db)
        set_status = text(
            "UPDATE skill_versions SET status = CAST(:s AS registry_version_status) WHERE skill_id = :id"
        )
        for bad in ("retired", "draft"):
            with pytest.raises(DBAPIError):
                await _in_savepoint(db, set_status, {"s": bad, "id": skill.id})
        async with db.begin_nested():
            await db.execute(set_status, {"s": "deprecated", "id": skill.id})
        with pytest.raises(DBAPIError):
            await _in_savepoint(db, set_status, {"s": "published", "id": skill.id})
        async with db.begin_nested():
            await db.execute(set_status, {"s": "retired", "id": skill.id})

    async def test_name_pattern_is_enforced_by_the_database(self, db):
        for bad in ("Upper", "has_underscore", "has space", ""):
            statement = text("INSERT INTO skills (id, tenant_id, name) VALUES (:id, :t, :n)")
            params = {"id": uuid.uuid4(), "t": TENANT_A, "n": bad}
            with pytest.raises(IntegrityError, match="ck_skills_name"):
                await _in_savepoint(db, statement, params)

    async def test_a_global_skill_cannot_be_public(self, db):
        statement = text("INSERT INTO skills (id, tenant_id, name) VALUES (:id, NULL, 'platform-wide')")
        with pytest.raises(IntegrityError, match="ck_skills_visibility_tenant"):
            await _in_savepoint(db, statement, {"id": uuid.uuid4()})

    async def test_name_is_unique_per_tenant_including_global(self, db):
        # A global row must be private (ck_skills_visibility_tenant); the column defaults to public.
        insert = text(
            "INSERT INTO skills (id, tenant_id, name, visibility) VALUES (:id, :t, 'same', "
            "CASE WHEN CAST(:t AS integer) IS NULL THEN 'private' ELSE 'public' END::registry_visibility)"
        )
        async with db.begin_nested():
            await db.execute(insert, {"id": uuid.uuid4(), "t": TENANT_A})
            await db.execute(insert, {"id": uuid.uuid4(), "t": TENANT_B})  # another tenant: fine
            await db.execute(insert, {"id": uuid.uuid4(), "t": None})
        for tenant in (TENANT_A, None):
            params = {"id": uuid.uuid4(), "t": tenant}
            with pytest.raises(IntegrityError, match="uq_skills_tenant_name_active"):
                await _in_savepoint(db, insert, params)

    async def test_retired_skill_frees_its_name(self, db):
        old = await published_skill(db)
        await skill_service.delete_skill(db, A, old.id, False)
        again = await skill_service.create_skill(db, A, skill_input(), False, "private")
        assert again.skill.id != old.id
        assert again.skill.status == "active"
        assert again.version.version == 1
        upload = skill_input()
        with pytest.raises(DuplicateEntityError):
            await skill_service.create_skill(db, A, upload, False, "private")
        upload = skill_input()
        with pytest.raises(AppError) as exc:
            await skill_service.add_skill_version(db, A, old.id, upload)
        assert exc.value.code == "SKILL_RETIRED"
        # the retired one frees the name again when the replacement is retired too
        await skill_service.delete_skill(db, A, again.skill.id, False)
        assert (await skill_service.create_skill(db, A, skill_input(), False)).skill.status == "active"

    async def test_skill_bindings_are_frozen_with_their_agent_version(self, db):
        skill = await published_skill(db)
        created, _ = await agent_with(db, [(skill.id, 1)])
        av = await _publish(db, created.agent.id, 1, A)
        sv = av.skills[0].skill_version_id
        for sql in (
            "UPDATE agent_skills SET pin_latest = true WHERE agent_version_id = :av",
            "DELETE FROM agent_skills WHERE agent_version_id = :av",
            "INSERT INTO agent_skills (agent_version_id, skill_version_id, skill_name) VALUES (:av, :sv, 'x')",
        ):
            statement = text(sql)
            with pytest.raises(DBAPIError, match="bindings cannot change"):
                await _in_savepoint(db, statement, {"av": av.id, "sv": sv})

    async def test_skill_name_is_unique_within_an_agent_version(self, db):
        alpha = await published_skill(db, name="alpha")
        created, _ = await agent_with(db, [(alpha.id, 1)])
        beta = await skill_service.create_skill(db, A, skill_input("beta"), False, "private")
        statement = text("INSERT INTO agent_skills (agent_version_id, skill_version_id, skill_name)"
                         " VALUES (:av, :sv, 'alpha')")
        with pytest.raises(IntegrityError, match="uq_agent_skills_name"):
            await _in_savepoint(db, statement, {"av": created.version.id, "sv": beta.version.id})


# ── skill CRUD ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestSkillFlows:
    async def test_create_stores_a_draft_with_its_hash(self, db):
        created = await skill_service.create_skill(db, A, skill_input(content="Do it."), False, "private")
        assert (created.skill.tenant_id, created.skill.status) == (TENANT_A, "active")
        v = created.version
        assert (v.version, v.status, v.content, v.size_bytes) == (1, "draft", "Do it.", 6)
        assert len(v.content_hash) == 64
        assert v.published_at is None

    async def test_a_new_skill_is_public_unless_asked_and_a_global_one_private(self, db):
        assert (await skill_service.create_skill(db, A, skill_input("open"), False)).skill.visibility == "public"
        closed = await skill_service.create_skill(db, A, skill_input("closed"), False, "private")
        assert closed.skill.visibility == "private"
        assert (await skill_service.create_skill(db, ADMIN, skill_input("platform"), True)).skill.visibility == "private"

    async def test_duplicate_name_is_409(self, db):
        await skill_service.create_skill(db, A, skill_input(), False, "private")
        upload = skill_input()
        with pytest.raises(DuplicateEntityError):
            await skill_service.create_skill(db, A, upload, False, "private")
        await skill_service.create_skill(db, B, skill_input(), False)  # another tenant

    async def test_upload_again_creates_a_new_draft_and_never_edits_a_published_one(self, db):
        skill = await published_skill(db, content="v1 text")
        v2 = await skill_service.add_skill_version(db, A, skill.id, skill_input(content="v2 text"))
        v3 = await skill_service.add_skill_version(db, A, skill.id, skill_input(content="v3 text"))
        assert (v2.version, v2.status, v3.version) == (2, "draft", 3)
        detail = await skill_service.get_skill(db, A, skill.id)
        assert [(v.version, v.status) for v in detail.versions] == [(1, "published"), (2, "draft"), (3, "draft")]
        for v in detail.versions:
            assert not hasattr(v, "content")
            assert (await skill_service.get_skill_version(db, A, skill.id, v.version)).content == f"v{v.version} text"

    async def test_detail_does_not_read_content_and_sizes_are_in_bytes(self, db):
        skill = await published_skill(db, content="é" * 50)  # 2 bytes per character
        statements = []
        from sqlalchemy import event

        conn = db.sync_session.get_bind()
        listener = lambda _c, _cur, statement, *_a: statements.append(statement)  # noqa: E731
        event.listen(conn, "before_cursor_execute", listener)
        try:
            detail = await skill_service.get_skill(db, A, skill.id)
        finally:
            event.remove(conn, "before_cursor_execute", listener)
        assert detail.versions[0].size_bytes == 100
        listing = next(s for s in statements if "FROM skill_versions" in s)
        select_list = listing.split(" FROM ")[0]
        assert "skill_versions.content," not in select_list
        assert "octet_length(skill_versions.content)" in select_list

    async def test_get_skill_version_is_404_for_unknown_version_and_other_tenants(self, db):
        skill = await published_skill(db)
        with pytest.raises(EntityNotFoundError):
            await skill_service.get_skill_version(db, A, skill.id, 9)
        with pytest.raises(EntityNotFoundError):
            await skill_service.get_skill_version(db, B, skill.id, 1)

    async def test_a_skills_name_cannot_change(self, db):
        skill = await published_skill(db)
        upload = skill_input(name="other-name")
        with pytest.raises(AppError) as exc:
            await skill_service.add_skill_version(db, A, skill.id, upload)
        assert exc.value.code == "SKILL_NAME_MISMATCH"

    async def test_publish_and_deprecate_steps(self, db):
        skill = await published_skill(db)
        with pytest.raises(AppError) as exc:
            await skill_service.publish_skill_version(db, A, skill.id, 1)
        assert exc.value.code == "VERSION_IMMUTABLE"
        v = await skill_service.deprecate_skill_version(db, A, skill.id, 1)
        assert v.status == "deprecated"
        with pytest.raises(AppError) as exc:
            await skill_service.deprecate_skill_version(db, A, skill.id, 1)
        assert exc.value.code == "INVALID_STATUS_TRANSITION"
        with pytest.raises(EntityNotFoundError):
            await skill_service.publish_skill_version(db, A, skill.id, 9)

    async def test_list_filters_by_status_and_shows_latest_versions(self, db):
        a = await published_skill(db, name="alpha")
        await skill_service.add_skill_version(db, A, a.id, skill_input("alpha", "newer description"))
        b = await published_skill(db, name="beta")
        await skill_service.delete_skill(db, A, b.id, False)
        items = {i.name: i for i in await _listed(lambda p: skill_service.list_skills(db, A, None, p))}
        assert (items["alpha"].latest_version, items["alpha"].latest_published_version) == (2, 1)
        assert items["alpha"].description == "newer description"
        assert {i.name for i in await _listed(lambda p: skill_service.list_skills(db, A, "active", p))} == {"alpha"}
        assert {i.name for i in await _listed(lambda p: skill_service.list_skills(db, A, "retired", p))} == {"beta"}

    async def test_cross_tenant_everything_is_404(self, db):
        skill = await published_skill(db, scope=A)
        calls = [
            skill_service.get_skill(db, B, skill.id),
            skill_service.add_skill_version(db, B, skill.id, skill_input()),
            skill_service.publish_skill_version(db, B, skill.id, 1),
            skill_service.deprecate_skill_version(db, B, skill.id, 1),
            skill_service.delete_skill(db, B, skill.id, False),
        ]
        for call in calls:
            with pytest.raises(EntityNotFoundError):
                await call
        assert skill.id not in {s.id for s in await _listed(lambda p: skill_service.list_skills(db, B, None, p))}
        assert (await skill_service.get_skill(db, A, skill.id)).id == skill.id

    async def test_global_skills_are_readable_by_all_and_writable_by_admin_only(self, db):
        upload = skill_input()
        with pytest.raises(InsufficientPermissionsError):
            await skill_service.create_skill(db, A, upload, True)
        created = await skill_service.create_skill(db, ADMIN, skill_input("shared"), True)
        assert created.skill.tenant_id is None
        await skill_service.publish_skill_version(db, ADMIN, created.skill.id, 1)
        for scope in (A, B):
            assert (await skill_service.get_skill(db, scope, created.skill.id)).name == "shared"
            assert "shared" in {s.name for s in await _listed(lambda p: skill_service.list_skills(db, scope, None, p))}
        for call in (
            skill_service.add_skill_version(db, A, created.skill.id, skill_input("shared")),
            skill_service.deprecate_skill_version(db, A, created.skill.id, 1),
            skill_service.delete_skill(db, A, created.skill.id, False),
        ):
            with pytest.raises(InsufficientPermissionsError):
                await call

    async def test_a_reader_without_a_tenant_is_refused(self, db):
        scope = CallerScope(None, False, False, "u")
        with pytest.raises(InsufficientPermissionsError):
            await _listed(lambda p: skill_service.list_skills(db, scope, None, p))

    async def test_retired_skill_takes_no_new_versions(self, db):
        skill = await published_skill(db)
        await skill_service.delete_skill(db, A, skill.id, False)
        upload = skill_input()
        with pytest.raises(AppError) as exc:
            await skill_service.add_skill_version(db, A, skill.id, upload)
        assert exc.value.code == "SKILL_RETIRED"


# ── agents with skills ──────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestAgentSkills:
    async def test_version_omitted_follows_latest_until_publish_pins_it(self, db):
        skill = await published_skill(db, content="first text")
        created, _ = await agent_with(db, [(skill.id, None)])
        draft = created.version.skills[0]
        assert (draft.version, draft.pin_latest, draft.name) == (1, True, "invoice-summary")

        await skill_service.add_skill_version(db, A, skill.id, skill_input(content="second text"))
        await skill_service.publish_skill_version(db, A, skill.id, 2)

        # The draft view already shows what publishing will pin.
        seen = (await agent_service.get_agent_version(db, A, created.agent.id, 1)).skills[0]
        assert (seen.version, seen.pin_latest) == (2, True)

        published = await _publish(db, created.agent.id, 1, A)
        bound = published.skills[0]
        assert (bound.version, bound.pin_latest) == (2, False)

        resolved = await internal_service.resolve_agent(db, created.agent.id, TENANT_A, None)
        assert [(s.name, s.description, s.content) for s in resolved.skills] == [
            ("invoice-summary", "Summarise an invoice.", "second text")
        ]

        # Later skill versions do not move a published agent.
        await skill_service.add_skill_version(db, A, skill.id, skill_input(content="third text"))
        await skill_service.publish_skill_version(db, A, skill.id, 3)
        again = await internal_service.resolve_agent(db, created.agent.id, TENANT_A, None)
        assert again.skills[0].content == "second text"
        assert again.agent_version_id == resolved.agent_version_id

    async def test_publish_share_locks_the_bound_skills(self, db):
        from sqlalchemy import event

        skill = await published_skill(db)
        created, _ = await agent_with(db, [(skill.id, None)])
        seen = []
        conn = db.sync_session.get_bind()
        listener = lambda _c, _cur, statement, *_a: seen.append(statement)  # noqa: E731
        event.listen(conn, "before_cursor_execute", listener)
        try:
            await _publish(db, created.agent.id, 1, A)
        finally:
            event.remove(conn, "before_cursor_execute", listener)
        locking = [s for s in seen if "FOR SHARE OF skills" in s]
        assert len(locking) == 1
        assert "agent_skills" in locking[0]

    async def test_publish_sees_a_skill_retired_after_it_was_loaded(self, db):
        skill = await published_skill(db)
        created, _ = await agent_with(db, [(skill.id, None)])
        from app.registry.models.skill import Skill

        loaded = await db.get(Skill, skill.id)  # held, so the session's identity map keeps it
        assert loaded.status == "active"
        # A retire that committed in between: the loaded row is stale.
        await db.execute(text("UPDATE skills SET status = 'retired' WHERE id = :id"), {"id": skill.id})
        assert loaded.status == "active"
        with pytest.raises(ValidationError):
            await _publish(db, created.agent.id, 1, A)

    async def test_explicit_version_stays_pinned(self, db):
        skill = await published_skill(db, content="first text")
        await skill_service.add_skill_version(db, A, skill.id, skill_input(content="second text"))
        await skill_service.publish_skill_version(db, A, skill.id, 2)
        created, _ = await agent_with(db, [(skill.id, 1)])
        published = await _publish(db, created.agent.id, 1, A)
        assert (published.skills[0].version, published.skills[0].pin_latest) == (1, False)
        resolved = await internal_service.resolve_agent(db, created.agent.id, TENANT_A, None)
        assert resolved.skills[0].content == "first text"

    async def test_spec_hash_covers_skills(self, db):
        skill = await published_skill(db)
        with_skill, service_id = await agent_with(db, [(skill.id, 1)], name="with-skill")
        without = await agent_service.create_agent(db, A, agent_body(service_id, [], name="without-skill"))
        a = await _publish(db, with_skill.agent.id, 1, A)
        b = await _publish(db, without.agent.id, 1, A)
        assert a.spec_hash != b.spec_hash

    async def test_resolved_agent_without_skills_has_an_empty_list(self, db):
        service_id = await model_service(db)
        created = await agent_service.create_agent(db, A, agent_body(service_id, [], name="plain"))
        await _publish(db, created.agent.id, 1, A)
        resolved = await internal_service.resolve_agent(db, created.agent.id, TENANT_A, None)
        assert resolved.skills == []

    async def test_skills_are_sorted_by_name(self, db):
        z = await published_skill(db, name="zeta")
        a = await published_skill(db, name="alpha")
        created, _ = await agent_with(db, [(z.id, None), (a.id, None)])
        published = await _publish(db, created.agent.id, 1, A)
        assert [s.name for s in published.skills] == ["alpha", "zeta"]
        resolved = await internal_service.resolve_agent(db, created.agent.id, TENANT_A, None)
        assert [s.name for s in resolved.skills] == ["alpha", "zeta"]

    async def test_a_global_skill_can_be_bound_by_a_tenant(self, db):
        shared = await published_skill(db, scope=ADMIN, name="shared", is_global=True)
        created, _ = await agent_with(db, [(shared.id, None)])
        await _publish(db, created.agent.id, 1, A)
        resolved = await internal_service.resolve_agent(db, created.agent.id, TENANT_A, None)
        assert [s.name for s in resolved.skills] == ["shared"]

    async def test_other_tenants_skill_is_404_when_binding(self, db):
        theirs = await published_skill(db, scope=B)
        service_id = await model_service(db)
        body = agent_body(service_id, [(theirs.id, None)])
        with pytest.raises(EntityNotFoundError):
            await agent_service.create_agent(db, A, body)
        body = agent_body(service_id, [(uuid.uuid4(), None)])
        with pytest.raises(EntityNotFoundError):
            await agent_service.create_agent(db, A, body)

    async def test_missing_version_is_404_when_binding(self, db):
        skill = await published_skill(db)
        service_id = await model_service(db)
        body = agent_body(service_id, [(skill.id, 7)])
        with pytest.raises(EntityNotFoundError):
            await agent_service.create_agent(db, A, body)

    async def test_two_skills_with_the_same_name_are_rejected(self, db):
        mine = await published_skill(db, name="same")
        shared = await published_skill(db, scope=ADMIN, name="same", is_global=True)
        service_id = await model_service(db)
        body = agent_body(service_id, [(mine.id, None), (shared.id, None)])
        with pytest.raises(ValidationError) as exc:
            await agent_service.create_agent(db, A, body)
        assert exc.value.code == "DUPLICATE_SKILL_NAME"

    async def test_skill_count_cap(self, db, monkeypatch):
        monkeypatch.setattr(agent_service.settings, "agent_max_skills", 2)
        skills = [await published_skill(db, name=f"s{i}") for i in range(3)]
        service_id = await model_service(db)
        body = agent_body(service_id, [(s.id, None) for s in skills])
        with pytest.raises(ValidationError) as exc:
            await agent_service.create_agent(db, A, body)
        assert exc.value.code == "TOO_MANY_SKILLS"
        await agent_service.create_agent(db, A, agent_body(service_id, [(s.id, None) for s in skills[:2]]))

    async def test_publish_requires_published_skill_versions(self, db):
        draft_only = await skill_service.create_skill(db, A, skill_input("draft-only"), False, "private")
        created, _ = await agent_with(db, [(draft_only.skill.id, None)])
        with pytest.raises(ValidationError) as exc:
            await _publish(db, created.agent.id, 1, A)
        assert exc.value.code == "SKILL_VERSION_NOT_PUBLISHED"
        assert exc.value.errors[0]["field"] == "skills.draft-only"
        # nothing was frozen
        again = await agent_service.get_agent_version(db, A, created.agent.id, 1)
        assert again.status == "draft"
        assert again.skills[0].pin_latest is True

        await skill_service.publish_skill_version(db, A, draft_only.skill.id, 1)
        assert (await _publish(db, created.agent.id, 1, A)).status == "published"

    async def test_publish_rejects_deprecated_and_retired(self, db):
        old = await published_skill(db, name="old")
        created, _ = await agent_with(db, [(old.id, 1)], name="a1")
        await skill_service.deprecate_skill_version(db, A, old.id, 1)
        with pytest.raises(ValidationError) as exc:
            await _publish(db, created.agent.id, 1, A)
        assert exc.value.code == "SKILL_VERSION_NOT_PUBLISHED"

        gone = await published_skill(db, name="gone")
        created2, _ = await agent_with(db, [(gone.id, 1)], name="a2")
        await skill_service.delete_skill(db, A, gone.id, False)
        with pytest.raises(ValidationError) as exc:
            await _publish(db, created2.agent.id, 1, A)
        assert "SKILL_NOT_ACTIVE" in [e["code"] for e in exc.value.errors]

    async def test_publish_rejects_a_tool_named_load_skill(self, db, gateway):
        _, tool = await published_server(db, gateway)
        skill = await published_skill(db)
        service_id = await model_service(db)
        body = AgentCreate.model_validate({
            "name": "clash", "model_service_id": service_id, "spec": SPEC,
            "bindings": [{"tool_id": str(tool.id), "exposed_name": "load_skill"}],
            "skills": [{"skill_id": str(skill.id)}],
        })
        created = await agent_service.create_agent(db, A, body)
        with pytest.raises(ValidationError) as exc:
            await _publish(db, created.agent.id, 1, A, gateway.executor)
        assert exc.value.code == "RESERVED_TOOL_NAME"

    async def test_update_draft_replaces_skills_and_published_is_409(self, db):
        a = await published_skill(db, name="alpha")
        b = await published_skill(db, name="beta")
        created, service_id = await agent_with(db, [(a.id, None)])
        body = AgentVersionBody.model_validate({
            "model_service_id": service_id, "spec": SPEC, "skills": [{"skill_id": str(b.id), "version": 1}],
        })
        updated = await agent_service.update_agent_version(db, A, created.agent.id, 1, body)
        assert [s.name for s in updated.skills] == ["beta"]
        cleared = await agent_service.update_agent_version(
            db, A, created.agent.id, 1, AgentVersionBody.model_validate({"model_service_id": service_id, "spec": SPEC})
        )
        assert cleared.skills == []
        await agent_service.update_agent_version(db, A, created.agent.id, 1, body)
        await _publish(db, created.agent.id, 1, A)
        with pytest.raises(AppError) as exc:
            await agent_service.update_agent_version(db, A, created.agent.id, 1, body)
        assert exc.value.code == "VERSION_IMMUTABLE"

    async def test_new_agent_version_copies_the_skills(self, db):
        skill = await published_skill(db)
        created, _ = await agent_with(db, [(skill.id, None)])
        await _publish(db, created.agent.id, 1, A)
        v2 = await agent_service.create_agent_version(db, A, created.agent.id, AgentVersionCreate(from_version=1))
        assert [(s.name, s.version) for s in v2.skills] == [("invoice-summary", 1)]
        v3 = await agent_service.create_agent_version(db, A, created.agent.id, AgentVersionCreate(from_version=2))
        assert v3.skills[0].skill_version_id == v2.skills[0].skill_version_id

    async def test_a_draft_agent_version_does_not_block_delete(self, db):
        skill = await published_skill(db)
        await agent_with(db, [(skill.id, 1)])
        assert (await skill_service.delete_skill(db, A, skill.id, False)).status == "retired"

    async def test_delete_is_blocked_while_a_published_agent_uses_the_skill(self, db):
        live = await published_skill(db, name="live")
        created, _ = await agent_with(db, [(live.id, 1)], name="live-agent")
        await _publish(db, created.agent.id, 1, A)

        with pytest.raises(AppError) as exc:
            await skill_service.delete_skill(db, A, live.id, False)
        assert (exc.value.code, exc.value.status_code) == ("SKILL_IN_USE", 409)
        with pytest.raises(InsufficientPermissionsError):
            await skill_service.delete_skill(db, A, live.id, True)  # force needs ADMIN
        assert (await skill_service.get_skill(db, A, live.id)).status == "active"

        retired = await skill_service.delete_skill(db, ADMIN, live.id, True)
        assert retired.status == "retired"

        # A retired skill is left out of what the agent resolves.
        resolved = await internal_service.resolve_agent(db, created.agent.id, TENANT_A, None)
        assert resolved.skills == []

    async def test_a_public_skill_nobody_else_uses_is_deleted_directly(self, db):
        created = await skill_service.create_skill(db, A, skill_input(), False)  # public by default
        await skill_service.publish_skill_version(db, A, created.skill.id, 1)
        assert (await skill_service.delete_skill(db, A, created.skill.id, False)).status == "retired"

    async def test_a_public_skill_other_institutions_use_must_be_made_private_first(self, db):
        from app.registry.schemas.sharing import VisibilityUpdate

        created = await skill_service.create_skill(db, A, skill_input(), False)
        await skill_service.publish_skill_version(db, A, created.skill.id, 1)
        agent, _ = await agent_with(db, [(created.skill.id, 1)], scope=B)
        await _publish(db, agent.agent.id, 1, B)
        with pytest.raises(AppError) as exc:
            await skill_service.delete_skill(db, A, created.skill.id, False)
        assert (exc.value.code, exc.value.status_code) == ("SKILL_SHARED", 409)
        await skill_service.set_skill_visibility(
            db, A, created.skill.id, VisibilityUpdate(visibility="private", confirm=True)
        )
        assert (await skill_service.delete_skill(db, A, created.skill.id, False)).status == "retired"

    async def test_deprecated_agent_versions_still_block_delete_but_retired_ones_do_not(self, db):
        skill = await published_skill(db)
        created, _ = await agent_with(db, [(skill.id, 1)])
        await _publish(db, created.agent.id, 1, A)
        await agent_service.step_agent_version_status(db, A, created.agent.id, 1, "deprecated")
        with pytest.raises(AppError) as exc:  # a deprecated agent version still runs when named
            await skill_service.delete_skill(db, A, skill.id, False)
        assert exc.value.code == "SKILL_IN_USE"
        await agent_service.step_agent_version_status(db, A, created.agent.id, 1, "retired")
        assert (await skill_service.delete_skill(db, A, skill.id, False)).status == "retired"

    async def test_a_deprecated_pinned_version_keeps_resolving(self, db):
        skill = await published_skill(db, content="kept")
        created, _ = await agent_with(db, [(skill.id, 1)])
        await _publish(db, created.agent.id, 1, A)
        await skill_service.deprecate_skill_version(db, A, skill.id, 1)
        resolved = await internal_service.resolve_agent(db, created.agent.id, TENANT_A, None)
        assert [s.content for s in resolved.skills] == ["kept"]
        with pytest.raises(AppError):  # still bound to a runnable agent version
            await skill_service.delete_skill(db, A, skill.id, False)

    async def test_deleting_an_unused_skill_is_idempotent(self, db):
        skill = await published_skill(db)
        assert (await skill_service.delete_skill(db, A, skill.id, False)).status == "retired"
        assert (await skill_service.delete_skill(db, A, skill.id, False)).status == "retired"


class TestHardening:
    async def test_other_institutions_dont_see_who_published_a_skill_version(self, db):
        created = await skill_service.create_skill(db, A, skill_input(), False)  # public by default
        await skill_service.publish_skill_version(db, A, created.skill.id, 1)
        own = await skill_service.get_skill_version(db, A, created.skill.id, 1)
        assert own.published_by == A.user_id
        other = await skill_service.get_skill_version(db, B, created.skill.id, 1)
        assert other.published_by is None
        (summary,) = (await skill_service.get_skill(db, B, created.skill.id)).versions
        assert summary.published_by is None
