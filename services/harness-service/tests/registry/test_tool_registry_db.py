"""Tool registry against the database, with discovery and test calls going
through the real gateway to an in-process MCP server: registration as drafts,
review tests and the review, edits and refresh sending a tool back to draft,
per-tenant API keys, and what other tenants see of a public server."""

import pytest
from ai4i_core.exceptions import AppError, EntityNotFoundError, InsufficientPermissionsError, ValidationError
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import text

from app.registry.schemas.sharing import VisibilityUpdate
from app.registry.schemas.tool import (
    ReviewBody,
    ToolCredentialSet,
    ToolServerUpdate,
    ToolTestBody,
    ToolVersionCreate,
    ToolVersionStatusBody,
    ToolVersionUpdate,
)
from app.registry.services import tool_service
from app.registry.services.listing import list_query
from tests.registry.support import (
    A,
    ADMIN,
    B,
    KEY_A,
    KEY_B,
    MCP_URL,
    READER_A,
    TENANT_A,
    USAGE_SCHEMA,
    publish_tool,
    published_server,
    register,
    usage_tool,
)

pytestmark = pytest.mark.asyncio


def _test(arguments=None):
    return ToolTestBody(arguments=arguments if arguments is not None else {"month": "2026-12"})


async def _tool(session, scope, tool_id):
    return await tool_service.get_tool(session, scope, tool_id)


def _v(detail, version=None):
    """A version of a ToolDetail: ``version``, else the newest."""
    return next(v for v in detail.versions if version is None or v.version == version)


async def _update(session, scope, tool_id, body, version=1):
    return await tool_service.update_version(session, scope, tool_id, version, body)


async def _run(session, scope, tool_id, body, gw, version=1):
    return await tool_service.test_version(session, scope, tool_id, version, body, gw.executor)


async def _review(session, scope, tool_id, body, version=1):
    return await tool_service.review_version(session, scope, tool_id, version, body)


async def _tests(session, scope, tool_id, version=1):
    return await tool_service.list_version_tests(session, scope, tool_id, version)


class TestRegistration:
    async def test_every_discovered_tool_starts_as_a_draft(self, session, gateway):
        gateway.upstream.tools = [usage_tool(), usage_tool("set_flag", annotations={})]
        server = await register(session, gateway)
        assert server.version == 1
        assert server.visibility == "public"
        assert server.auth_header == "X-Api-Key"
        assert server.credential.model_dump() == {"own": True, "default": False, "owner": False}
        assert {t.name: (t.version, t.status, t.published_version, t.side_effect) for t in server.tools} == {
            "get_usage": (1, "draft", None, "read"),
            "set_flag": (1, "draft", None, "write"),
        }

    async def test_discovery_sends_the_key_in_its_header_and_stores_it_encrypted(self, session, gateway):
        server = await register(session, gateway)
        (listing,) = gateway.upstream.calls("tools/list")
        assert listing["headers"]["x-api-key"] == KEY_A
        stored = await session.scalar(
            text("SELECT api_key FROM tool_credentials WHERE tool_server_id = :s AND tenant_id = :t"),
            {"s": server.id, "t": TENANT_A},
        )
        assert stored.startswith("enc:v1:") and KEY_A not in stored
        config = await session.scalar(text("SELECT config FROM tool_servers WHERE id = :s"), {"s": server.id})
        assert config == {"endpoint_url": MCP_URL, "protocol_version": config["protocol_version"], "auth_header": "X-Api-Key"}
        assert KEY_A not in str(server.model_dump())

    async def test_a_key_needs_its_header(self):
        from app.registry.schemas.tool import ToolServerCreate

        with pytest.raises(PydanticValidationError, match="auth_header is required with api_key"):
            ToolServerCreate(name="in.acme.x", source_type="mcp_remote", endpoint_url=MCP_URL, api_key="k")

    async def test_a_global_server_is_admin_only_and_private(self, session, gateway):
        with pytest.raises(InsufficientPermissionsError):
            await register(session, gateway, A, **{"global": True})
        server = await register(session, gateway, ADMIN, **{"global": True})
        assert (server.tenant_id, server.visibility) == (None, "private")
        # Its key is the default key, used by every tenant without its own.
        assert server.credential.model_dump() == {"own": False, "default": True, "owner": False}

    async def test_a_reader_cannot_register(self, session, gateway):
        with pytest.raises(InsufficientPermissionsError):
            await register(session, gateway, READER_A)


class TestReview:
    async def test_a_passing_test_and_approval_publish_the_tool(self, session, gateway):
        server = await register(session, gateway)
        tool_id = server.tools[0].id
        await _update(session, A, tool_id, ToolVersionUpdate(output_schema=USAGE_SCHEMA))
        test = await _run(session, A, tool_id, _test(), gateway)
        assert test.passed and test.current
        assert test.arguments == {"month": "2026-12"}
        assert test.result.status == "ok" and test.result.output_errors == []
        call = gateway.upstream.calls("tools/call")[-1]
        assert call["body"]["params"] == {"name": "get_usage", "arguments": {"month": "2026-12"}}
        assert call["headers"]["x-api-key"] == KEY_A

        v1 = _v(await _review(session, A, tool_id, ReviewBody(decision="approve", comment="Looks right")))
        assert (v1.version, v1.status) == (1, "published")
        assert (v1.reviewed_by, v1.published_by, v1.review_comment) == ("user-a", "user-a", "Looks right")
        assert v1.reviewed_at is not None and v1.published_at is not None

    async def test_publishing_needs_an_output_schema(self, session, gateway):
        server = await register(session, gateway)
        tool_id = server.tools[0].id
        assert (await _run(session, A, tool_id, _test(), gateway)).passed
        with pytest.raises(AppError) as exc:
            await _review(session, A, tool_id, ReviewBody(decision="approve"))
        assert exc.value.code == "OUTPUT_SCHEMA_REQUIRED"

    async def test_publishing_needs_a_test_of_the_current_definition(self, session, gateway):
        server = await register(session, gateway)
        tool_id = server.tools[0].id
        await _update(session, A, tool_id, ToolVersionUpdate(output_schema={"type": "object"}))
        with pytest.raises(AppError) as exc:
            await _review(session, A, tool_id, ReviewBody(decision="approve"))
        assert exc.value.code == "TEST_REQUIRED"
        await _run(session, A, tool_id, _test(), gateway)
        # A new output schema is a new definition: the earlier test no longer counts.
        await _update(session, A, tool_id, ToolVersionUpdate(output_schema=USAGE_SCHEMA))
        with pytest.raises(AppError) as exc:
            await _review(session, A, tool_id, ReviewBody(decision="approve"))
        assert exc.value.code == "TEST_REQUIRED"
        (old,) = await _tests(session, A, tool_id)
        assert old.current is False

    async def test_output_breaking_the_schema_fails_the_test_and_blocks_approval(self, session, gateway):
        server = await register(session, gateway)
        tool_id = server.tools[0].id
        schema = {**USAGE_SCHEMA, "properties": {**USAGE_SCHEMA["properties"], "calls": {"type": "string"}}}
        await _update(session, A, tool_id, ToolVersionUpdate(output_schema=schema))
        test = await _run(session, A, tool_id, _test(), gateway)
        assert not test.passed
        assert test.result.error_code == "OUTPUT_SCHEMA_MISMATCH"
        assert test.result.output_errors == ["calls: 42 is not of type 'string'"]
        # The reviewer gets the output in the answer; the record keeps only the verdict.
        assert '"calls": 42' in test.result.content
        assert test.error_code == "OUTPUT_SCHEMA_MISMATCH"
        (stored,) = await _tests(session, A, tool_id)
        assert (stored.passed, stored.error_code, stored.result) == (False, "OUTPUT_SCHEMA_MISMATCH", None)
        assert stored.arguments == {"month": "2026-12"}
        with pytest.raises(AppError) as exc:
            await _review(session, A, tool_id, ReviewBody(decision="approve"))
        assert exc.value.code == "TEST_FAILED"

    async def test_a_failing_call_fails_the_test(self, session, gateway):
        gateway.upstream.results["get_usage"] = lambda args: {
            "content": [{"type": "text", "text": "upstream broke"}], "isError": True,
        }
        server = await register(session, gateway)
        test = await _run(session, A, server.tools[0].id, _test(), gateway)
        assert not test.passed and test.result.error_code == test.error_code == "UPSTREAM_ERROR"

    async def test_arguments_breaking_the_input_schema_fail_without_calling(self, session, gateway):
        server = await register(session, gateway)
        test = await _run(session, A, server.tools[0].id, _test({"month": 5}), gateway)
        assert not test.passed and test.result.error_code == "INVALID_ARGUMENTS"
        assert gateway.upstream.calls("tools/call") == []

    async def test_reject_needs_a_comment_and_sets_review_failed(self, session, gateway):
        with pytest.raises(PydanticValidationError, match="comment is required to reject"):
            ReviewBody(decision="reject", comment="  ")
        server = await register(session, gateway)
        v1 = _v(await _review(
            session, A, server.tools[0].id, ReviewBody(decision="reject", comment="Returns the wrong month.")
        ))
        assert (v1.status, v1.review_comment, v1.reviewed_by) == ("review_failed", "Returns the wrong month.", "user-a")
        assert v1.published_at is None

    async def test_a_failed_tool_can_be_fixed_tested_and_approved(self, session, gateway):
        server = await register(session, gateway)
        tool_id = server.tools[0].id
        await _review(session, A, tool_id, ReviewBody(decision="reject", comment="No schema."))
        v1 = _v(await publish_tool(session, gateway, tool_id))
        assert v1.status == "published" and v1.review_comment is None

    async def test_a_published_version_is_not_reviewed_or_edited_again(self, session, gateway):
        server, _ = await published_server(session, gateway)
        tool_id = server.tools[0].id
        with pytest.raises(AppError) as exc:
            await _review(session, A, tool_id, ReviewBody(decision="reject", comment="x"))
        assert exc.value.code == "VERSION_NOT_EDITABLE"
        with pytest.raises(AppError) as exc:
            await _update(session, A, tool_id, ToolVersionUpdate(timeout_ms=5000))
        assert exc.value.code == "VERSION_NOT_EDITABLE"

    async def test_tests_are_kept_newest_first(self, session, gateway):
        server = await register(session, gateway)
        tool_id = server.tools[0].id
        first = await _run(session, A, tool_id, _test({"month": "2026-01"}), gateway)
        # tested_at is now(), fixed for the test's one transaction: date the first test back
        # so the order doesn't depend on where Postgres happens to store the rows.
        await session.execute(
            text("UPDATE tool_tests SET tested_at = tested_at - interval '1 second' WHERE id = :id"),
            {"id": first.id},
        )
        await _run(session, A, tool_id, _test({"month": "2026-02"}), gateway)
        tests = await _tests(session, A, tool_id)
        assert [t.arguments["month"] for t in tests] == ["2026-02", "2026-01"]
        assert all(t.tested_by == "user-a" for t in tests)

    async def test_only_the_owner_tests_and_reviews(self, session, gateway):
        server, tool = await published_server(session, gateway)
        with pytest.raises(EntityNotFoundError):
            await _run(session, B, tool.id, _test(), gateway)
        with pytest.raises(EntityNotFoundError):
            await tool_service.set_version_status(session, B, tool.id, 1, ToolVersionStatusBody(status="deprecated"))
        with pytest.raises(EntityNotFoundError):
            await _tests(session, B, tool.id)
        with pytest.raises(InsufficientPermissionsError):
            await _review(session, READER_A, tool.id, ReviewBody(decision="approve"))

    async def test_a_suspended_server_is_not_tested(self, session, gateway):
        server = await register(session, gateway)
        await tool_service.update_server(session, A, server.id, ToolServerUpdate(status="suspended"))
        with pytest.raises(AppError) as exc:
            await _run(session, A, server.tools[0].id, _test(), gateway)
        assert exc.value.code == "TOOL_SERVER_NOT_ACTIVE"


class TestVersions:
    """A published version never changes and never goes back to draft: a
    change is a new version."""

    async def test_a_new_version_copies_a_published_one_and_the_old_keeps_running(self, session, gateway):
        server, tool = await published_server(session, gateway)
        before = (await tool_service.get_server(session, A, server.id)).version
        detail = await tool_service.create_version(session, A, tool.id, ToolVersionCreate(from_version=1))
        v2 = _v(detail)
        assert (v2.version, v2.status, v2.output_schema) == (2, "draft", USAGE_SCHEMA)
        assert _v(detail, 1).status == "published"
        updated = await _update(session, A, tool.id, ToolVersionUpdate(output_schema={"type": "object"}), version=2)
        assert _v(updated, 2).definition_hash != _v(updated, 1).definition_hash
        assert (await tool_service.get_server(session, A, server.id)).version == before + 1
        listed = next(t for t in (await tool_service.list_tools(session, A, list_query("mine"))).items if t.id == tool.id)
        assert (listed.version, listed.status, listed.published_version) == (2, "draft", 1)

    async def test_one_version_in_review_at_a_time(self, session, gateway):
        server, tool = await published_server(session, gateway)
        await tool_service.create_version(session, A, tool.id, ToolVersionCreate(from_version=1))
        with pytest.raises(AppError) as exc:
            await tool_service.create_version(session, A, tool.id, ToolVersionCreate(from_version=1))
        assert exc.value.code == "VERSION_IN_REVIEW"

    async def test_limits_of_a_draft_change_without_a_new_server_version(self, session, gateway):
        server = await register(session, gateway)
        before = (await tool_service.get_server(session, A, server.id)).version
        v1 = _v(await _update(session, A, server.tools[0].id, ToolVersionUpdate(timeout_ms=5000, max_output_bytes=1024)))
        assert (v1.status, v1.timeout_ms, v1.max_output_bytes) == ("draft", 5000, 1024)
        assert (await tool_service.get_server(session, A, server.id)).version == before

    async def test_deprecate_then_retire(self, session, gateway):
        _, tool = await published_server(session, gateway)
        with pytest.raises(AppError) as exc:
            await tool_service.set_version_status(session, A, tool.id, 1, ToolVersionStatusBody(status="retired"))
        assert exc.value.code == "INVALID_STATUS_TRANSITION"
        deprecated = await tool_service.set_version_status(session, A, tool.id, 1, ToolVersionStatusBody(status="deprecated"))
        assert _v(deprecated).status == "deprecated"
        retired = await tool_service.set_version_status(session, A, tool.id, 1, ToolVersionStatusBody(status="retired"))
        assert _v(retired).status == "retired"
        with pytest.raises(AppError) as exc:
            await _run(session, A, tool.id, _test(), gateway)
        assert exc.value.code == "VERSION_RETIRED"

    async def test_a_published_version_is_immutable_in_the_database(self, session, gateway):
        from tests.registry.support import in_savepoint

        _, tool = await published_server(session, gateway)
        statement = text("UPDATE tool_versions SET description = 'x' WHERE tool_id = :t")
        with pytest.raises(Exception, match="only the status steps"):
            await in_savepoint(session, statement, {"t": tool.id})

    async def test_refresh_adds_new_versions_and_marks_removed_tools(self, session, gateway):
        gateway.upstream.tools = [usage_tool(), usage_tool("old_tool"), usage_tool("draft_tool")]
        server = await register(session, gateway)
        ids = {t.name: t.id for t in server.tools}
        await publish_tool(session, gateway, ids["get_usage"])
        await publish_tool(session, gateway, ids["old_tool"])
        before = (await tool_service.get_server(session, A, server.id)).version
        gateway.upstream.tools = [
            usage_tool(description="Usage for a month, in calls"),
            usage_tool("draft_tool", description="Changed while in review"),
            usage_tool("new_tool"),
        ]

        data = await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
        assert {(c.name, c.version, c.change) for c in data.changes} == {
            ("new_tool", 1, "added"), ("get_usage", 2, "changed"), ("draft_tool", 1, "changed"),
            ("old_tool", None, "removed"),
        }
        listed = {t.name: (t.version, t.status, t.published_version, t.removed_at is not None) for t in data.server.tools}
        assert listed == {
            "get_usage": (2, "draft", 1, False),  # v1 keeps running
            "draft_tool": (1, "draft", None, False),  # updated in place
            "new_tool": (1, "draft", None, False),
            "old_tool": (1, "published", 1, True),  # not called until listed again
        }
        assert data.server.version == before + 1
        changed = await _tool(session, A, ids["get_usage"])
        assert _v(changed, 2).description == "Usage for a month, in calls"
        assert _v(changed, 1).description != "Usage for a month, in calls"
        # The output schema the owner set is kept: the upstream gives none.
        assert _v(changed, 2).output_schema == USAGE_SCHEMA

    async def test_a_retired_tool_that_comes_back_gets_a_new_draft(self, session, gateway):
        server, tool = await published_server(session, gateway)
        for step in ("deprecated", "retired"):
            await tool_service.set_version_status(session, A, tool.id, 1, ToolVersionStatusBody(status=step))
        data = await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
        assert [(c.version, c.change) for c in data.changes] == [(2, "changed")]
        assert [(v.version, v.status) for v in (await _tool(session, A, tool.id)).versions] == [(2, "draft"), (1, "retired")]

    async def test_another_tenants_hidden_versions_dont_match_a_status_filter(self, session, gateway):
        server, tool = await published_server(session, gateway)
        await tool_service.create_version(session, A, tool.id, ToolVersionCreate(from_version=1))
        drafts = (await tool_service.list_tools(session, B, list_query("shared"), "draft")).items
        assert tool.id not in {t.id for t in drafts}
        published = (await tool_service.list_tools(session, B, list_query("shared"), "published")).items
        assert tool.id in {t.id for t in published}
        assert tool.id in {t.id for t in (await tool_service.list_tools(session, A, list_query("mine"), "draft")).items}

    async def test_a_tool_deprecated_while_another_tenant_lists_it_is_left_out(self, session, gateway, monkeypatch):
        from app.registry.repositories.tool_repository import ToolRepository

        _, tool = await published_server(session, gateway)
        read_versions = ToolRepository.versions_of

        async def deprecated_meanwhile(repo, tool_ids):
            # The owner deprecates the only published version between the two reads.
            await tool_service.set_version_status(session, A, tool.id, 1, ToolVersionStatusBody(status="deprecated"))
            return await read_versions(repo, tool_ids)

        monkeypatch.setattr(ToolRepository, "versions_of", deprecated_meanwhile)
        items = (await tool_service.list_tools(session, B, list_query("shared"))).items
        assert tool.id not in {t.id for t in items}

    async def test_a_second_change_updates_the_draft_version(self, session, gateway):
        server, tool = await published_server(session, gateway)
        gateway.upstream.tools = [usage_tool(description="v2")]
        await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
        gateway.upstream.tools = [usage_tool(description="v2 again")]
        data = await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
        assert [(c.version, c.change) for c in data.changes] == [(2, "changed")]
        assert [v.version for v in (await _tool(session, A, tool.id)).versions] == [2, 1]

    async def test_refresh_without_changes_keeps_the_review(self, session, gateway):
        server, tool = await published_server(session, gateway)
        before = (await tool_service.get_server(session, A, server.id)).version
        data = await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
        assert data.changes == [] and data.server.version == before
        assert _v(await _tool(session, A, tool.id)).status == "published"

    async def test_an_invalid_output_schema_is_rejected(self):
        with pytest.raises(PydanticValidationError, match="not a valid JSON Schema"):
            ToolVersionUpdate(output_schema={"type": "nope"})


class TestSharing:
    async def test_other_tenants_see_published_tools_of_public_servers_only(self, session, gateway):
        gateway.upstream.tools = [usage_tool(), usage_tool("draft_tool")]
        server = await register(session, gateway)
        await publish_tool(session, gateway, next(t.id for t in server.tools if t.name == "get_usage"))
        seen = (await tool_service.list_tools(session, B, list_query("shared"))).items
        assert [t.name for t in seen] == ["get_usage"]
        (item,) = seen
        assert item.owned is False and item.status == "published"

        detail = await tool_service.get_server(session, B, server.id)
        assert [t.name for t in detail.tools] == ["get_usage"]
        assert detail.openapi_doc is None and detail.owned is False
        draft_id = next(t.id for t in server.tools if t.name == "draft_tool")
        with pytest.raises(EntityNotFoundError):
            await tool_service.get_tool(session, B, draft_id)

    async def test_a_private_server_is_not_shared(self, session, gateway):
        server, tool = await published_server(session, gateway, visibility="private")
        assert (await tool_service.list_tools(session, B, list_query("shared"))).items == []
        with pytest.raises(EntityNotFoundError):
            await tool_service.get_server(session, B, server.id)
        with pytest.raises(EntityNotFoundError):
            await tool_service.get_tool(session, B, tool.id)

    async def test_others_get_the_url_without_its_userinfo_or_query(self, session, gateway):
        server, tool = await published_server(session, gateway, endpoint_url="https://u:p@mcp.tools.test/mcp?key=s")
        assert (await tool_service.get_server(session, A, server.id)).endpoint_url == "https://u:p@mcp.tools.test/mcp?key=s"
        assert (await tool_service.get_server(session, B, server.id)).endpoint_url == "https://mcp.tools.test/mcp"
        assert (await tool_service.get_tool(session, B, tool.id)).tool_server.endpoint_url == "https://mcp.tools.test/mcp"

    async def test_unsharing_needs_confirmation(self, session, gateway):
        server, _ = await published_server(session, gateway)
        with pytest.raises(AppError) as exc:
            await tool_service.set_server_visibility(session, A, server.id, VisibilityUpdate(visibility="private"))
        assert exc.value.code == "CONFIRMATION_REQUIRED"
        data = await tool_service.set_server_visibility(
            session, A, server.id, VisibilityUpdate(visibility="private", confirm=True)
        )
        assert data.visibility == "private"

    async def test_only_the_owner_changes_visibility(self, session, gateway):
        server, _ = await published_server(session, gateway)
        with pytest.raises(EntityNotFoundError):
            await tool_service.set_server_visibility(
                session, B, server.id, VisibilityUpdate(visibility="private", confirm=True)
            )


class TestKeys:
    async def test_another_tenant_stores_its_own_key_and_tests_never_use_the_owners(self, session, gateway):
        server, tool = await published_server(session, gateway)
        assert (await tool_service.get_server(session, B, server.id)).credential.model_dump() == {
            "own": False, "default": False, "owner": False,
        }
        state = await tool_service.set_credential(session, B, server.id, ToolCredentialSet(api_key=KEY_B))
        assert state.model_dump() == {"own": True, "default": False, "owner": False}
        from app.registry.repositories.tool_repository import ToolRepository
        from app.registry.services.call_targets import call_target
        from app.registry.models.tool import Tool, ToolServer

        repo = ToolRepository(session)
        row, srv = await session.get(Tool, tool.id), await session.get(ToolServer, server.id)
        version = await repo.get_version(tool.id, 1)
        assert call_target(row, version, srv, await repo.credential_for(server.id, B.tenant_id)).credential.secret == KEY_B
        assert call_target(row, version, srv, await repo.credential_for(server.id, A.tenant_id)).credential.secret == KEY_A
        # A tenant with no key of its own and no default gets none.
        assert await repo.credential_for(server.id, 424242) is None

        await tool_service.delete_credential(session, B, server.id, default=False)
        assert await repo.credential_for(server.id, B.tenant_id) is None

    async def test_a_default_key_is_for_global_servers_and_admin_only(self, session, gateway):
        server, _ = await published_server(session, gateway)
        with pytest.raises(AppError) as exc:
            await tool_service.set_credential(session, A, server.id, ToolCredentialSet(api_key="x", default=True))
        assert exc.value.code == "DEFAULT_KEY_NOT_ALLOWED"
        global_server = await register(session, gateway, ADMIN, **{"global": True})
        from app.registry.repositories.tool_repository import ToolRepository

        assert (await ToolRepository(session).credential_for(global_server.id, TENANT_A)).tenant_id is None
        state = await tool_service.set_credential(session, B, global_server.id, ToolCredentialSet(api_key=KEY_B))
        assert state.model_dump() == {"own": True, "default": True, "owner": False}
        assert (await ToolRepository(session).credential_for(global_server.id, B.tenant_id)).tenant_id == B.tenant_id

    async def test_a_server_without_a_key_header_takes_no_key(self, session, gateway):
        server = await register(session, gateway, api_key=None)
        with pytest.raises(AppError) as exc:
            await tool_service.set_credential(session, A, server.id, ToolCredentialSet(api_key="x"))
        assert exc.value.code == "CREDENTIAL_NOT_USED"

    async def test_a_private_server_takes_no_key_from_others(self, session, gateway):
        server, _ = await published_server(session, gateway, visibility="private")
        with pytest.raises(EntityNotFoundError):
            await tool_service.set_credential(session, B, server.id, ToolCredentialSet(api_key=KEY_B))

    async def test_a_key_needs_a_tenant(self, session, gateway):
        from app.registry.services.scope import CallerScope

        server, _ = await published_server(session, gateway)
        no_tenant = CallerScope(tenant_id=None, is_admin=True, can_write=True, user_id="admin")
        with pytest.raises(ValidationError):
            await tool_service.set_credential(session, no_tenant, server.id, ToolCredentialSet(api_key="x"))


class TestServers:
    async def test_list_counts_tools_by_status(self, session, gateway):
        gateway.upstream.tools = [usage_tool(), usage_tool("b"), usage_tool("c")]
        server = await register(session, gateway)
        await publish_tool(session, gateway, next(t.id for t in server.tools if t.name == "get_usage"))
        (row,) = [s for s in (await tool_service.list_servers(session, A))[0] if s.id == server.id]
        assert (row.tool_count, row.published_count, row.draft_count) == (3, 1, 2)
        assert all(s.id != server.id for s in (await tool_service.list_servers(session, B))[0])

    async def test_changing_the_key_header_is_a_new_server_version(self, session, gateway):
        server = await register(session, gateway)
        item = await tool_service.update_server(session, A, server.id, ToolServerUpdate(auth_header="Authorization"))
        assert (item.auth_header, item.version) == ("Authorization", 2)
        item = await tool_service.update_server(session, A, server.id, ToolServerUpdate(status="suspended"))
        assert (item.status, item.version) == ("suspended", 2)

    async def test_a_tool_shows_its_servers_status(self, session, gateway):
        # A suspended server's tools keep their own status; the server's is shown with them.
        server, tool = await published_server(session, gateway)
        await tool_service.update_server(session, A, server.id, ToolServerUpdate(status="suspended"))
        (item,) = [t for t in (await tool_service.list_tools(session, A, list_query("all"))).items if t.id == tool.id]
        assert (item.status, item.tool_server.status) == ("published", "suspended")
        assert (await tool_service.get_tool(session, A, tool.id)).tool_server.status == "suspended"


_OPENAPI_DOC = {
    "openapi": "3.0.3",
    "info": {"title": "crm", "version": "1"},
    "servers": [{"url": "https://crm.example/v1"}],
    "paths": {"/accounts": {"get": {"operationId": "list_accounts", "summary": "List accounts.",
                                    "responses": {"200": {"description": "ok"}}}}},
}


class TestReviewFindings:
    async def test_a_bearer_scheme_is_written_into_the_header(self, session, gateway):
        await register(session, gateway, auth_header="Authorization", auth_scheme="Bearer")
        (listing,) = gateway.upstream.calls("tools/list")
        assert listing["headers"]["authorization"] == f"Bearer {KEY_A}"

    async def test_a_global_tools_tests_are_admins_only(self, session, gateway):
        server = await register(session, gateway, ADMIN, **{"global": True})
        tool_id = server.tools[0].id
        await _run(session, ADMIN, tool_id, _test(), gateway)
        assert len(await _tests(session, ADMIN, tool_id)) == 1
        with pytest.raises(EntityNotFoundError):
            await _tests(session, A, tool_id)

    async def test_a_tenant_removes_its_key_after_the_server_goes_private(self, session, gateway):
        from app.registry.repositories.tool_repository import ToolRepository

        server, _ = await published_server(session, gateway)
        await tool_service.set_credential(session, B, server.id, ToolCredentialSet(api_key=KEY_B))
        await tool_service.set_server_visibility(
            session, A, server.id, VisibilityUpdate(visibility="private", confirm=True)
        )
        state = await tool_service.delete_credential(session, B, server.id, default=False)
        assert state.own is False
        assert await ToolRepository(session).get_credential(server.id, B.tenant_id) is None

    async def test_only_owner_and_admin_see_a_global_servers_openapi_doc(self, session, gateway):
        server = await register(
            session, gateway, ADMIN, api_key=None, source_type="openapi", openapi_doc=_OPENAPI_DOC, **{"global": True}
        )
        assert (await tool_service.get_server(session, ADMIN, server.id)).openapi_doc is not None
        assert (await tool_service.get_server(session, A, server.id)).openapi_doc is None

    async def test_removing_a_default_key_of_a_server_you_cant_see_is_404(self, session, gateway):
        server, _ = await published_server(session, gateway, visibility="private")
        with pytest.raises(EntityNotFoundError):
            await tool_service.delete_credential(session, B, server.id, default=True)

    async def test_removing_your_key_gives_one_answer_for_missing_and_hidden_servers(self, session, gateway):
        import uuid

        server, _ = await published_server(session, gateway, visibility="private")
        messages = set()
        for server_id in (server.id, uuid.uuid4()):
            with pytest.raises(EntityNotFoundError) as exc:
                await tool_service.delete_credential(session, B, server_id, default=False)
            messages.add(str(exc.value).replace(str(server_id), "<id>"))
        assert len(messages) == 1
