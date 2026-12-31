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
    ToolUpdate,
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


class TestRegistration:
    async def test_every_discovered_tool_starts_as_a_draft(self, session, gateway):
        gateway.upstream.tools = [usage_tool(), usage_tool("set_flag", annotations={})]
        server = await register(session, gateway)
        assert server.version == 1
        assert server.visibility == "public"
        assert server.auth_header == "X-Api-Key"
        assert server.credential.model_dump() == {"own": True, "default": False, "owner": False}
        assert {t.name: (t.status, t.side_effect) for t in server.tools} == {
            "get_usage": ("draft", "read"),
            "set_flag": ("draft", "write"),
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
        await tool_service.update_tool(session, A, tool_id, ToolUpdate(output_schema=USAGE_SCHEMA))
        test = await tool_service.test_tool(session, A, tool_id, _test(), gateway.executor)
        assert test.passed and test.current
        assert test.arguments == {"month": "2026-12"}
        assert test.result.status == "ok" and test.result.output_errors == []
        call = gateway.upstream.calls("tools/call")[-1]
        assert call["body"]["params"] == {"name": "get_usage", "arguments": {"month": "2026-12"}}
        assert call["headers"]["x-api-key"] == KEY_A

        tool = await tool_service.review_tool(session, A, tool_id, ReviewBody(decision="approve", comment="Looks right"))
        assert tool.status == "published"
        assert (tool.reviewed_by, tool.published_by, tool.review_comment) == ("user-a", "user-a", "Looks right")
        assert tool.reviewed_at is not None and tool.published_at is not None

    async def test_publishing_needs_an_output_schema(self, session, gateway):
        server = await register(session, gateway)
        tool_id = server.tools[0].id
        assert (await tool_service.test_tool(session, A, tool_id, _test(), gateway.executor)).passed
        with pytest.raises(AppError) as exc:
            await tool_service.review_tool(session, A, tool_id, ReviewBody(decision="approve"))
        assert exc.value.code == "OUTPUT_SCHEMA_REQUIRED"

    async def test_publishing_needs_a_test_of_the_current_definition(self, session, gateway):
        server = await register(session, gateway)
        tool_id = server.tools[0].id
        await tool_service.update_tool(session, A, tool_id, ToolUpdate(output_schema={"type": "object"}))
        with pytest.raises(AppError) as exc:
            await tool_service.review_tool(session, A, tool_id, ReviewBody(decision="approve"))
        assert exc.value.code == "TEST_REQUIRED"
        await tool_service.test_tool(session, A, tool_id, _test(), gateway.executor)
        # A new output schema is a new definition: the earlier test no longer counts.
        await tool_service.update_tool(session, A, tool_id, ToolUpdate(output_schema=USAGE_SCHEMA))
        with pytest.raises(AppError) as exc:
            await tool_service.review_tool(session, A, tool_id, ReviewBody(decision="approve"))
        assert exc.value.code == "TEST_REQUIRED"
        (old,) = await tool_service.list_tool_tests(session, A, tool_id)
        assert old.current is False

    async def test_output_breaking_the_schema_fails_the_test_and_blocks_approval(self, session, gateway):
        server = await register(session, gateway)
        tool_id = server.tools[0].id
        schema = {**USAGE_SCHEMA, "properties": {**USAGE_SCHEMA["properties"], "calls": {"type": "string"}}}
        await tool_service.update_tool(session, A, tool_id, ToolUpdate(output_schema=schema))
        test = await tool_service.test_tool(session, A, tool_id, _test(), gateway.executor)
        assert not test.passed
        assert test.result.error_code == "OUTPUT_SCHEMA_MISMATCH"
        assert test.result.output_errors == ["calls: 42 is not of type 'string'"]
        # The reviewer gets the output in the answer; the record keeps only the verdict.
        assert '"calls": 42' in test.result.content
        assert test.error_code == "OUTPUT_SCHEMA_MISMATCH"
        (stored,) = await tool_service.list_tool_tests(session, A, tool_id)
        assert (stored.passed, stored.error_code, stored.result) == (False, "OUTPUT_SCHEMA_MISMATCH", None)
        assert stored.arguments == {"month": "2026-12"}
        with pytest.raises(AppError) as exc:
            await tool_service.review_tool(session, A, tool_id, ReviewBody(decision="approve"))
        assert exc.value.code == "TEST_FAILED"

    async def test_a_failing_call_fails_the_test(self, session, gateway):
        gateway.upstream.results["get_usage"] = lambda args: {
            "content": [{"type": "text", "text": "upstream broke"}], "isError": True,
        }
        server = await register(session, gateway)
        test = await tool_service.test_tool(session, A, server.tools[0].id, _test(), gateway.executor)
        assert not test.passed and test.result.error_code == test.error_code == "UPSTREAM_ERROR"

    async def test_arguments_breaking_the_input_schema_fail_without_calling(self, session, gateway):
        server = await register(session, gateway)
        test = await tool_service.test_tool(session, A, server.tools[0].id, _test({"month": 5}), gateway.executor)
        assert not test.passed and test.result.error_code == "INVALID_ARGUMENTS"
        assert gateway.upstream.calls("tools/call") == []

    async def test_reject_needs_a_comment_and_sets_review_failed(self, session, gateway):
        with pytest.raises(PydanticValidationError, match="comment is required to reject"):
            ReviewBody(decision="reject", comment="  ")
        server = await register(session, gateway)
        tool = await tool_service.review_tool(
            session, A, server.tools[0].id, ReviewBody(decision="reject", comment="Returns the wrong month.")
        )
        assert (tool.status, tool.review_comment, tool.reviewed_by) == ("review_failed", "Returns the wrong month.", "user-a")
        assert tool.published_at is None

    async def test_a_failed_tool_can_be_fixed_tested_and_approved(self, session, gateway):
        server = await register(session, gateway)
        tool_id = server.tools[0].id
        await tool_service.review_tool(session, A, tool_id, ReviewBody(decision="reject", comment="No schema."))
        tool = await publish_tool(session, gateway, tool_id)
        assert tool.status == "published" and tool.review_comment is None

    async def test_a_published_tool_is_not_reviewed_again(self, session, gateway):
        server, _ = await published_server(session, gateway)
        with pytest.raises(AppError) as exc:
            await tool_service.review_tool(session, A, server.tools[0].id, ReviewBody(decision="reject", comment="x"))
        assert exc.value.code == "INVALID_STATUS_TRANSITION"

    async def test_tests_are_kept_newest_first(self, session, gateway):
        server = await register(session, gateway)
        tool_id = server.tools[0].id
        first = await tool_service.test_tool(session, A, tool_id, _test({"month": "2026-01"}), gateway.executor)
        # tested_at is now(), fixed for the test's one transaction: date the first test back
        # so the order doesn't depend on where Postgres happens to store the rows.
        await session.execute(
            text("UPDATE tool_tests SET tested_at = tested_at - interval '1 second' WHERE id = :id"),
            {"id": first.id},
        )
        await tool_service.test_tool(session, A, tool_id, _test({"month": "2026-02"}), gateway.executor)
        tests = await tool_service.list_tool_tests(session, A, tool_id)
        assert [t.arguments["month"] for t in tests] == ["2026-02", "2026-01"]
        assert all(t.tested_by == "user-a" for t in tests)

    async def test_only_the_owner_tests_and_reviews(self, session, gateway):
        server, tool = await published_server(session, gateway)
        with pytest.raises(EntityNotFoundError):
            await tool_service.test_tool(session, B, tool.id, _test(), gateway.executor)
        with pytest.raises(EntityNotFoundError):
            await tool_service.set_tool_enabled(session, B, tool.id, enabled=False)
        with pytest.raises(EntityNotFoundError):
            await tool_service.list_tool_tests(session, B, tool.id)
        with pytest.raises(InsufficientPermissionsError):
            await tool_service.review_tool(session, READER_A, tool.id, ReviewBody(decision="approve"))

    async def test_a_suspended_server_is_not_tested(self, session, gateway):
        server = await register(session, gateway)
        await tool_service.update_server(session, A, server.id, ToolServerUpdate(status="suspended"))
        with pytest.raises(AppError) as exc:
            await tool_service.test_tool(session, A, server.tools[0].id, _test(), gateway.executor)
        assert exc.value.code == "TOOL_SERVER_NOT_ACTIVE"


class TestChanges:
    async def test_a_new_output_schema_sends_a_published_tool_back_to_draft(self, session, gateway):
        server, tool = await published_server(session, gateway)
        before = (await tool_service.get_server(session, A, server.id)).version
        updated = await tool_service.update_tool(session, A, tool.id, ToolUpdate(output_schema={"type": "object"}))
        assert updated.status == "draft"
        assert (updated.reviewed_at, updated.published_at) == (None, None)
        assert (await tool_service.get_server(session, A, server.id)).version == before + 1

    async def test_limits_change_without_a_new_review(self, session, gateway):
        server, tool = await published_server(session, gateway)
        before = (await tool_service.get_server(session, A, server.id)).version
        updated = await tool_service.update_tool(session, A, tool.id, ToolUpdate(timeout_ms=5000, max_output_bytes=1024))
        assert (updated.status, updated.timeout_ms, updated.max_output_bytes) == ("published", 5000, 1024)
        assert (await tool_service.get_server(session, A, server.id)).version == before

    async def test_refresh_adds_changes_and_removes(self, session, gateway):
        gateway.upstream.tools = [usage_tool(), usage_tool("old_tool")]
        server = await register(session, gateway)
        ids = {t.name: t.id for t in server.tools}
        await publish_tool(session, gateway, ids["get_usage"])
        before = (await tool_service.get_server(session, A, server.id)).version
        gateway.upstream.tools = [usage_tool(description="Usage for a month, in calls"), usage_tool("new_tool")]

        data = await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
        assert {(c.name, c.change) for c in data.changes} == {
            ("new_tool", "added"), ("get_usage", "changed"), ("old_tool", "removed"),
        }
        listed = {t.name: (t.status, t.removed_at is not None) for t in data.server.tools}
        assert listed == {
            "get_usage": ("draft", False),  # changed upstream: back to draft, not called until approved again
            "new_tool": ("draft", False),
            "old_tool": ("draft", True),  # marked removed: not called until listed again
        }
        assert data.server.version == before + 1
        changed = await _tool(session, A, ids["get_usage"])
        assert changed.description == "Usage for a month, in calls"
        # The output schema the owner set is kept: the upstream gives none.
        assert changed.output_schema == USAGE_SCHEMA

    async def test_a_removed_tool_is_restored_when_listed_again(self, session, gateway):
        server, tool = await published_server(session, gateway)
        gateway.upstream.tools = []
        await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
        assert (await _tool(session, A, tool.id)).removed_at is not None
        gateway.upstream.tools = [usage_tool()]
        data = await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
        assert [(c.name, c.change) for c in data.changes] == [("get_usage", "restored")]
        restored = await _tool(session, A, tool.id)
        assert restored.removed_at is None and restored.status == "published"

    async def test_refresh_without_changes_keeps_the_review(self, session, gateway):
        server, tool = await published_server(session, gateway)
        before = (await tool_service.get_server(session, A, server.id)).version
        data = await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
        assert data.changes == [] and data.server.version == before
        assert (await _tool(session, A, tool.id)).status == "published"

    async def test_disable_and_enable(self, session, gateway):
        _, tool = await published_server(session, gateway)
        disabled = await tool_service.set_tool_enabled(session, A, tool.id, enabled=False)
        assert disabled.status == "disabled"
        enabled = await tool_service.set_tool_enabled(session, A, tool.id, enabled=True)
        assert enabled.status == "draft" and enabled.published_at is None
        with pytest.raises(AppError) as exc:
            await tool_service.set_tool_enabled(session, A, tool.id, enabled=False)
        assert exc.value.code == "INVALID_STATUS_TRANSITION"

    async def test_an_invalid_output_schema_is_rejected(self):
        with pytest.raises(PydanticValidationError, match="not a valid JSON Schema"):
            ToolUpdate(output_schema={"type": "nope"})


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
        assert call_target(row, srv, await repo.credential_for(server.id, B.tenant_id)).credential.secret == KEY_B
        assert call_target(row, srv, await repo.credential_for(server.id, A.tenant_id)).credential.secret == KEY_A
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
        # No tenant (ADMIN, the drift check): the server's default key.
        assert (await ToolRepository(session).credential_for(global_server.id, None)).tenant_id is None
        state = await tool_service.set_credential(session, B, global_server.id, ToolCredentialSet(api_key=KEY_B))
        assert state.model_dump() == {"own": True, "default": True, "owner": False}
        assert (await ToolRepository(session).credential_for(global_server.id, B.tenant_id)).tenant_id == B.tenant_id

    async def test_a_global_server_refreshes_with_its_default_key(self, session, gateway):
        # The drift check refreshes as the server's owner, which for a global server is no tenant.
        global_server = await register(session, gateway, ADMIN, **{"global": True})
        calls = len(gateway.upstream.calls("tools/list"))
        data = await tool_service.refresh_server(session, ADMIN, global_server.id, gateway.discoverer)
        assert data.changes == []
        listed = gateway.upstream.calls("tools/list")
        assert len(listed) == calls + 1 and listed[-1]["headers"]["x-api-key"]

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
        await tool_service.test_tool(session, ADMIN, tool_id, _test(), gateway.executor)
        assert len(await tool_service.list_tool_tests(session, ADMIN, tool_id)) == 1
        with pytest.raises(EntityNotFoundError):
            await tool_service.list_tool_tests(session, A, tool_id)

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


class TestHardening:
    async def test_only_the_newest_tests_are_kept_with_the_pass_review_reads(self, session, gateway, monkeypatch):
        from app.registry.repositories.tool_repository import ToolRepository

        monkeypatch.setattr(tool_service, "TEST_LIST_LIMIT", 2)
        server = await register(session, gateway)
        tool_id = server.tools[0].id
        await tool_service.update_tool(session, A, tool_id, ToolUpdate(output_schema=USAGE_SCHEMA))
        assert (await tool_service.test_tool(session, A, tool_id, _test(), gateway.executor)).passed
        for _ in range(3):
            failed = await tool_service.test_tool(session, A, tool_id, _test({"month": 5}), gateway.executor)
            assert not failed.passed
        kept = await ToolRepository(session).list_tests(tool_id, 100)
        # The two newest, and the older pass of the current definition.
        assert [t.passed for t in kept] == [False, False, True]

    async def test_pruning_keeps_each_tenants_newest_pass(self, session, gateway):
        # latest_passing_tests reads passes per tenant: another tenant's newer pass must not evict this one.
        from datetime import datetime, timedelta, timezone

        from app.registry.models.tool import ToolTest
        from app.registry.repositories.tool_repository import ToolRepository

        server = await register(session, gateway)
        repo = ToolRepository(session)
        tool = await repo.get_tool(server.tools[0].id)
        start = datetime.now(timezone.utc) - timedelta(hours=1)
        rows = [(TENANT_A, True), (None, True), (TENANT_A, False), (TENANT_A, False), (TENANT_A, False)]
        for minute, (tenant_id, passed) in enumerate(rows):
            await repo.add(ToolTest(
                tool_id=tool.id, tenant_id=tenant_id, definition_hash=tool.definition_hash, arguments={},
                passed=passed, tested_by="user-a", tested_at=start + timedelta(minutes=minute),
            ))
        await repo.prune_tests(tool.id, 2, tool.definition_hash)
        kept = await repo.list_tests(tool.id, 100)
        assert len(kept) == 4  # the two newest, and each tenant's newest pass
        assert {t.tenant_id for t in kept if t.passed} == {TENANT_A, None}

    async def test_other_tenants_dont_see_who_reviewed_or_published_a_tool(self, session, gateway):
        server = await register(session, gateway)
        tool_id = server.tools[0].id
        await tool_service.update_tool(session, A, tool_id, ToolUpdate(output_schema=USAGE_SCHEMA))
        assert (await tool_service.test_tool(session, A, tool_id, _test(), gateway.executor)).passed
        await tool_service.review_tool(session, A, tool_id, ReviewBody(decision="approve", comment="Internal note."))
        own = await _tool(session, A, tool_id)
        assert (own.review_comment, own.reviewed_by, own.published_by) == ("Internal note.", "user-a", "user-a")
        other = await _tool(session, B, tool_id)
        assert (other.review_comment, other.reviewed_by, other.published_by) == (None, None, None)
