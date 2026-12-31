"""Agent registry against the database, with test calls going through the
real gateway: binding tools, the review test (every bound tool called once,
any failure fails it), the review, the publish checks, the DB triggers, and
what a run of the agent resolves to for its owner and for other tenants."""

import pytest
from ai4i_core.exceptions import AppError, EntityNotFoundError, ValidationError
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.registry.schemas.agent import AgentTestBody, AgentVersionBody, AgentVersionCreate
from app.registry.schemas.sharing import VisibilityUpdate
from app.registry.schemas.tool import ReviewBody, ToolCredentialSet, ToolServerShareKey, ToolServerUpdate, ToolUpdate
from app.registry.services import agent_service, resolve, tool_service
from app.registry.services.listing import list_query
from tests.registry.support import (
    A,
    B,
    KEY_A,
    KEY_B,
    SPEC,
    TENANT_A,
    TENANT_B,
    agent_body,
    in_savepoint,
    model_service,
    publish_agent,
    publish_tool,
    published_server,
    register,
    usage_tool,
    server_body,
)

pytestmark = pytest.mark.asyncio


async def _test(session, gw, agent_id, version=1, scope=A, arguments=None):
    return await agent_service.test_agent_version(
        session, scope, agent_id, version, AgentTestBody(arguments=arguments or {}), gw.executor
    )


async def _approve(session, agent_id, version=1, scope=A, comment=None):
    return await agent_service.review_agent_version(
        session, scope, agent_id, version, ReviewBody(decision="approve", comment=comment)
    )


async def _agent(session, gw, tool_id, scope=A, **kwargs):
    service_id = await model_service(session)
    return await agent_service.create_agent(session, scope, agent_body(service_id, [(tool_id, "get_usage")], **kwargs))


class TestBinding:
    async def test_an_own_draft_tool_can_be_bound(self, session, gateway):
        server = await register(session, gateway)
        created = await _agent(session, gateway, server.tools[0].id)
        assert created.version.status == "draft"
        (binding,) = created.version.bindings
        assert (binding.exposed_name, binding.tool_status) == ("get_usage", "draft")
        assert created.agent.visibility == "public"

    async def test_another_tenants_tool_is_bound_once_published_on_a_public_server(self, session, gateway):
        server = await register(session, gateway)
        with pytest.raises(EntityNotFoundError):
            await _agent(session, gateway, server.tools[0].id, scope=B)
        await publish_tool(session, gateway, server.tools[0].id)
        created = await _agent(session, gateway, server.tools[0].id, scope=B)
        assert created.version.bindings[0].tool_status == "published"

    async def test_a_tool_on_a_private_server_is_not_bound_by_others(self, session, gateway):
        _, tool = await published_server(session, gateway, visibility="private")
        with pytest.raises(EntityNotFoundError):
            await _agent(session, gateway, tool.id, scope=B)


class TestReviewTest:
    async def test_every_tool_is_called_with_the_arguments_of_its_passing_test(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        calls_before = len(gateway.upstream.calls("tools/call"))
        test = await _test(session, gateway, created.agent.id)
        assert test.passed and test.current
        (result,) = test.results
        assert (result.exposed_name, result.passed, result.arguments) == ("get_usage", True, {"month": "2026-12"})
        assert result.result.status == "ok"
        # The record keeps each tool's arguments and verdict, not its output.
        (stored,) = (await agent_service.list_agent_version_tests(session, A, created.agent.id, 1))[0].results
        assert (stored.passed, stored.arguments, stored.result) == (True, {"month": "2026-12"}, None)
        raw = await session.scalar(text("SELECT results FROM agent_version_tests ORDER BY tested_at DESC LIMIT 1"))
        assert "result" not in raw[0]
        assert len(gateway.upstream.calls("tools/call")) == calls_before + 1
        assert gateway.upstream.calls("tools/call")[-1]["headers"]["x-api-key"] == KEY_A

    async def test_given_arguments_are_used(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        test = await _test(session, gateway, created.agent.id, arguments={"get_usage": {"month": "2025-01"}})
        assert test.results[0].arguments == {"month": "2025-01"}

    async def test_an_unpublished_tool_fails_the_test_without_a_call(self, session, gateway):
        server = await register(session, gateway)
        created = await _agent(session, gateway, server.tools[0].id)
        test = await _test(session, gateway, created.agent.id, arguments={"get_usage": {"month": "2026-12"}})
        assert not test.passed
        assert (test.results[0].error_code, test.results[0].message) == ("TOOL_NOT_PUBLISHED", "The tool is draft.")
        assert gateway.upstream.calls("tools/call") == []

    async def test_a_tool_without_arguments_to_use_fails(self, session, gateway):
        # A tool published before review tests existed (migrated data) has no test to take arguments from.
        _, tool = await published_server(session, gateway)
        await session.execute(text("DELETE FROM tool_tests WHERE tool_id = :t"), {"t": tool.id})
        created = await _agent(session, gateway, tool.id)
        calls_before = len(gateway.upstream.calls("tools/call"))
        test = await _test(session, gateway, created.agent.id)
        assert not test.passed
        assert test.results[0].error_code == "TEST_INPUT_MISSING"
        assert len(gateway.upstream.calls("tools/call")) == calls_before
        # Arguments given for it make the test call it.
        test = await _test(session, gateway, created.agent.id, arguments={"get_usage": {"month": "2026-12"}})
        assert test.passed

    async def test_any_failing_tool_fails_the_agent(self, session, gateway):
        gateway.upstream.tools = [usage_tool(), usage_tool("get_report")]
        server = await register(session, gateway)
        ids = {t.name: t.id for t in server.tools}
        await publish_tool(session, gateway, ids["get_usage"])
        await publish_tool(session, gateway, ids["get_report"])
        service_id = await model_service(session)
        created = await agent_service.create_agent(
            session, A, agent_body(service_id, [(ids["get_usage"], "usage"), (ids["get_report"], "report")])
        )
        gateway.upstream.results["get_report"] = lambda args: {"content": [{"type": "text", "text": "x"}], "isError": True}
        test = await _test(session, gateway, created.agent.id)
        assert not test.passed
        assert {r.exposed_name: r.passed for r in test.results} == {"report": False, "usage": True}

    async def test_arguments_for_tools_the_version_lacks_are_rejected(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        with pytest.raises(ValidationError):
            await _test(session, gateway, created.agent.id, arguments={"nope": {}})

    async def test_an_agent_without_tools_passes(self, session, gateway):
        service_id = await model_service(session)
        created = await agent_service.create_agent(session, A, agent_body(service_id))
        test = await _test(session, gateway, created.agent.id)
        assert test.passed and test.results == []

    async def test_only_the_owner_tests(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        with pytest.raises(EntityNotFoundError):
            await _test(session, gateway, created.agent.id, scope=B)


class TestReview:
    async def test_approval_publishes_after_a_passing_test(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        with pytest.raises(AppError) as exc:
            await _approve(session, created.agent.id)
        assert exc.value.code == "TEST_REQUIRED"
        await _test(session, gateway, created.agent.id)
        version = await _approve(session, created.agent.id, comment="Checked")
        assert version.status == "published"
        assert (version.reviewed_by, version.published_by, version.review_comment) == ("user-a", "user-a", "Checked")
        assert version.spec_hash is not None and version.reviewed_at is not None

    async def test_a_failed_test_blocks_approval(self, session, gateway):
        server = await register(session, gateway)
        created = await _agent(session, gateway, server.tools[0].id)
        await _test(session, gateway, created.agent.id, arguments={"get_usage": {"month": "2026-12"}})
        with pytest.raises(AppError) as exc:
            await _approve(session, created.agent.id)
        assert exc.value.code == "TEST_FAILED"

    async def test_a_tool_change_after_the_test_needs_a_new_test(self, session, gateway):
        server, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        await _test(session, gateway, created.agent.id)
        # The tool's definition changes and it is reviewed again: the agent's test is stale.
        await tool_service.update_tool(session, A, tool.id, ToolUpdate(output_schema={"type": "object"}))
        await publish_tool(session, gateway, tool.id, schema={"type": "object"})
        (stale,) = [t for t in await agent_service.list_agent_version_tests(session, A, created.agent.id, 1)]
        assert stale.current is False
        with pytest.raises(AppError) as exc:
            await _approve(session, created.agent.id)
        assert exc.value.code == "TEST_REQUIRED"

    async def test_the_publish_checks_still_apply(self, session, gateway):
        _, tool = await published_server(session, gateway)
        service_id = await model_service(session, supports_tools=False)
        created = await agent_service.create_agent(session, A, agent_body(service_id, [(tool.id, "get_usage")]))
        await _test(session, gateway, created.agent.id)
        with pytest.raises(ValidationError) as exc:
            await _approve(session, created.agent.id)
        assert exc.value.code == "MODEL_NOT_TOOL_CAPABLE"

    async def test_an_unknown_model_service_is_reported(self, session, gateway):
        created = await agent_service.create_agent(session, A, agent_body("svc-missing"))
        await _test(session, gateway, created.agent.id)
        with pytest.raises(ValidationError) as exc:
            await _approve(session, created.agent.id)
        assert exc.value.code == "MODEL_SERVICE_NOT_FOUND"

    async def test_reject_then_edit_returns_the_version_to_draft(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        rejected = await agent_service.review_agent_version(
            session, A, created.agent.id, 1, ReviewBody(decision="reject", comment="Wrong instructions.")
        )
        assert (rejected.status, rejected.review_comment) == ("review_failed", "Wrong instructions.")
        body = AgentVersionBody.model_validate(
            {"model_service_id": created.version.model_service_id, "spec": {**SPEC, "instructions": "Better."},
             "bindings": [{"tool_id": str(tool.id), "exposed_name": "get_usage"}]}
        )
        edited = await agent_service.update_agent_version(session, A, created.agent.id, 1, body)
        assert (edited.status, edited.review_comment, edited.reviewed_by) == ("draft", None, None)
        assert (await publish_agent(session, gateway, created.agent.id)).status == "published"

    async def test_a_failed_version_can_be_approved_after_a_new_passing_test(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        await agent_service.review_agent_version(
            session, A, created.agent.id, 1, ReviewBody(decision="reject", comment="Tool was down.")
        )
        version = await publish_agent(session, gateway, created.agent.id)
        assert version.status == "published" and version.review_comment is None

    async def test_a_published_version_is_not_reviewed_or_edited(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        await publish_agent(session, gateway, created.agent.id)
        with pytest.raises(AppError) as exc:
            await agent_service.review_agent_version(
                session, A, created.agent.id, 1, ReviewBody(decision="reject", comment="x")
            )
        assert exc.value.code == "INVALID_STATUS_TRANSITION"
        body = AgentVersionBody.model_validate({"model_service_id": "x", "spec": SPEC})
        with pytest.raises(AppError) as exc:
            await agent_service.update_agent_version(session, A, created.agent.id, 1, body)
        assert exc.value.code == "VERSION_IMMUTABLE"

    async def test_a_new_version_copies_the_tools_and_starts_as_a_draft(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        await publish_agent(session, gateway, created.agent.id)
        v2 = await agent_service.create_agent_version(session, A, created.agent.id, AgentVersionCreate(from_version=1))
        assert (v2.version, v2.status, [b.tool_id for b in v2.bindings]) == (2, "draft", [tool.id])

    async def test_deprecate_and_retire(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        await publish_agent(session, gateway, created.agent.id)
        assert (await agent_service.step_agent_version_status(session, A, created.agent.id, 1, "deprecated")).status == "deprecated"
        assert (await agent_service.step_agent_version_status(session, A, created.agent.id, 1, "retired")).status == "retired"

    async def test_reject_needs_a_comment(self):
        with pytest.raises(PydanticValidationError):
            ReviewBody(decision="reject")


class TestTriggers:
    async def test_a_published_version_and_its_tools_are_frozen(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        version = await publish_agent(session, gateway, created.agent.id)
        with pytest.raises(DBAPIError, match="only the status steps"):
            await in_savepoint(session, text("UPDATE agent_versions SET spec = '{}' WHERE id = :id"), {"id": version.id})
        with pytest.raises(DBAPIError, match="bindings cannot change"):
            await in_savepoint(
                session, text("DELETE FROM agent_tools WHERE agent_version_id = :id"), {"id": version.id}
            )
        with pytest.raises(DBAPIError, match="bindings cannot change"):
            await in_savepoint(
                session,
                text("INSERT INTO agent_tools (agent_version_id, exposed_name, tool_id) VALUES (:v, 'extra', :t)"),
                {"v": version.id, "t": tool.id},
            )

    async def test_a_failed_version_stays_editable(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        await agent_service.review_agent_version(
            session, A, created.agent.id, 1, ReviewBody(decision="reject", comment="x")
        )
        await in_savepoint(
            session, text("UPDATE agent_versions SET spec = spec WHERE id = :id"), {"id": created.version.id}
        )


class TestResolve:
    async def test_a_published_agent_resolves_with_its_tools(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        await publish_agent(session, gateway, created.agent.id)
        agent = await resolve.resolve_agent(session, created.agent.id, TENANT_A, None)
        assert [t.exposed_name for t in agent.tools] == ["get_usage"]
        assert agent.unavailable_tools == []
        binding = await resolve.resolve_bound_tool(session, agent.agent_version_id, "get_usage", TENANT_A)
        assert binding.credential.secret == KEY_A and binding.tool_status == "published"

    async def test_a_tool_gone_upstream_is_not_called_until_it_is_back(self, session, gateway):
        server, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        await publish_agent(session, gateway, created.agent.id)
        upstream = gateway.upstream.tools
        gateway.upstream.tools = []
        refreshed = await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
        assert [c.change for c in refreshed.changes] == ["removed"]
        detail = await tool_service.get_tool(session, A, tool.id)
        assert detail.removed_at is not None and detail.status == "published"
        agent = await resolve.resolve_agent(session, created.agent.id, TENANT_A, None)
        assert agent.unavailable_tools == ["'get_usage' is no longer on its server"]
        binding = await resolve.resolve_bound_tool(session, agent.agent_version_id, "get_usage", TENANT_A)
        assert binding.tool_removed is True
        # Listed again: the tool runs as published, and the agent keeps its binding.
        gateway.upstream.tools = upstream
        refreshed = await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
        assert [c.change for c in refreshed.changes] == ["restored"]
        assert (await tool_service.get_tool(session, A, tool.id)).removed_at is None
        agent = await resolve.resolve_agent(session, created.agent.id, TENANT_A, None)
        assert agent.unavailable_tools == []

    async def test_a_refresh_names_the_agents_it_stops_and_why(self, session, gateway):
        gateway.upstream.tools = [usage_tool(), usage_tool("get_rates")]
        server = await register(session, gateway)
        ids = {t.name: t.id for t in server.tools}
        for tool_id in ids.values():
            await publish_tool(session, gateway, tool_id)
        service_id = await model_service(session)
        both = await agent_service.create_agent(
            session, A, agent_body(service_id, [(ids["get_usage"], "get_usage"), (ids["get_rates"], "get_rates")], name="both")
        )
        await publish_agent(session, gateway, both.agent.id)
        rates = await agent_service.create_agent(session, A, agent_body(service_id, [(ids["get_rates"], "get_rates")], name="rates"))
        await publish_agent(session, gateway, rates.agent.id)
        # Never published: it doesn't run anyway, so the refresh didn't stop it.
        await agent_service.create_agent(session, A, agent_body(service_id, [(ids["get_usage"], "get_usage")], name="draft-only"))

        gateway.upstream.tools = [usage_tool(description="Usage, in INR")]  # get_usage changed, get_rates gone
        refreshed = await tool_service.refresh_server(session, A, server.id, gateway.discoverer)

        stopped = {a.name: sorted((t.name, t.change) for t in a.tools) for a in refreshed.stopped_agents}
        assert stopped == {
            "both": [("get_rates", "removed"), ("get_usage", "changed")],
            "rates": [("get_rates", "removed")],
        }
        assert refreshed.other_stopped_agents == 0
        agent = await resolve.resolve_agent(session, both.agent.id, TENANT_A, None)
        assert len(agent.unavailable_tools) == 2

    async def test_a_refresh_without_changes_stops_no_agent(self, session, gateway):
        server, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        await publish_agent(session, gateway, created.agent.id)
        refreshed = await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
        assert refreshed.stopped_agents == [] and refreshed.other_stopped_agents == 0

    async def test_other_institutions_stopped_agents_are_counted_not_named(self, session, gateway):
        server, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id, scope=B)
        await tool_service.set_credential(session, B, server.id, ToolCredentialSet(api_key=KEY_B))
        await publish_agent(session, gateway, created.agent.id, scope=B, arguments={"get_usage": {"month": "2026-12"}})
        gateway.upstream.tools = [usage_tool(description="Usage, in INR")]
        refreshed = await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
        assert refreshed.stopped_agents == []
        assert refreshed.other_stopped_agents == 1

    async def test_an_agent_bound_to_a_removed_tool_is_not_published(self, session, gateway):
        server, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        test = await agent_service.test_agent_version(
            session, A, created.agent.id, 1, AgentTestBody(arguments={"get_usage": {"month": "2026-12"}}), gateway.executor
        )
        assert test.passed
        gateway.upstream.tools = []
        await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
        with pytest.raises(AppError) as exc:
            await agent_service.review_agent_version(session, A, created.agent.id, 1, ReviewBody(decision="approve"))
        assert "no longer on its server" in exc.value.message

    async def test_another_tenant_cant_bind_a_removed_tool(self, session, gateway):
        server, tool = await published_server(session, gateway)
        gateway.upstream.tools = []
        await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
        with pytest.raises(EntityNotFoundError):
            await _agent(session, gateway, tool.id, scope=B)

    async def test_publishing_an_agent_share_locks_its_tools(self, session, gateway, monkeypatch):
        from app.registry.repositories.tool_repository import ToolRepository

        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        locked = []
        real = ToolRepository.lock_tools

        async def spy(self, ids):
            ids = list(ids)
            locked.append(ids)
            await real(self, ids)

        monkeypatch.setattr(ToolRepository, "lock_tools", spy)
        await publish_agent(session, gateway, created.agent.id)
        assert locked == [[tool.id]]

    async def test_a_tool_back_in_review_makes_the_agent_unavailable(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        await publish_agent(session, gateway, created.agent.id)
        await tool_service.update_tool(session, A, tool.id, ToolUpdate(output_schema={"type": "object"}))
        agent = await resolve.resolve_agent(session, created.agent.id, TENANT_A, None)
        assert agent.tools == []
        assert agent.unavailable_tools == ["'get_usage' is draft"]
        binding = await resolve.resolve_bound_tool(session, agent.agent_version_id, "get_usage", TENANT_A)
        assert binding.tool_status == "draft"

    async def test_another_tenant_runs_a_public_agent_with_its_own_key(self, session, gateway):
        server, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        await publish_agent(session, gateway, created.agent.id)
        agent = await resolve.resolve_agent(session, created.agent.id, TENANT_B, None)
        assert agent.unavailable_tools == ["'get_usage' needs an API key your institution has not set"]
        binding = await resolve.resolve_bound_tool(session, agent.agent_version_id, "get_usage", TENANT_B)
        assert binding.credential is None  # never tenant A's key

        await tool_service.set_credential(session, B, server.id, ToolCredentialSet(api_key=KEY_B))
        agent = await resolve.resolve_agent(session, created.agent.id, TENANT_B, None)
        assert agent.unavailable_tools == []
        binding = await resolve.resolve_bound_tool(session, agent.agent_version_id, "get_usage", TENANT_B)
        assert binding.credential.secret == KEY_B

    async def test_unsharing_the_server_stops_other_tenants_agents(self, session, gateway):
        server, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id, scope=B)
        await tool_service.set_credential(session, B, server.id, ToolCredentialSet(api_key=KEY_B))
        # B tests A's tool with its own arguments: A's are never reused.
        await publish_agent(session, gateway, created.agent.id, scope=B, arguments={"get_usage": {"month": "2026-12"}})
        await tool_service.set_server_visibility(
            session, A, server.id, VisibilityUpdate(visibility="private", confirm=True)
        )
        agent = await resolve.resolve_agent(session, created.agent.id, TENANT_B, None)
        assert agent.unavailable_tools == ["'get_usage' is no longer shared by its owner"]
        with pytest.raises(AppError) as exc:
            await resolve.resolve_bound_tool(session, agent.agent_version_id, "get_usage", TENANT_B)
        assert exc.value.code == "TOOL_NOT_SHARED"

    async def test_a_private_agent_is_not_found_by_others(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id, visibility="private")
        await publish_agent(session, gateway, created.agent.id)
        with pytest.raises(EntityNotFoundError):
            await resolve.resolve_agent(session, created.agent.id, TENANT_B, None)
        assert [a.name for a in (await agent_service.list_agents(session, B, list_query("shared"))).items] == []

    async def test_others_see_a_public_agent_once_published_without_its_tools(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        assert (await agent_service.list_agents(session, B, list_query("shared"))).items == []
        await publish_agent(session, gateway, created.agent.id)
        (item,) = (await agent_service.list_agents(session, B, list_query("shared"))).items
        assert (item.name, item.owned, item.latest_published_version) == ("usage-helper", False, 1)
        version = await agent_service.get_agent_version(session, B, created.agent.id, 1)
        assert version.spec is None
        assert [(b.exposed_name, b.tool_id, b.tool_status) for b in version.bindings] == [("get_usage", None, None)]

    async def test_model_capability_comes_from_model_management(self, session, gateway):
        service_id = await model_service(session, parallel=True)
        created = await agent_service.create_agent(session, A, agent_body(service_id))
        await publish_agent(session, gateway, created.agent.id)
        agent = await resolve.resolve_agent(session, created.agent.id, TENANT_A, None)
        assert agent.supports_parallel_tool_calls is True


class TestReviewFindings:
    async def test_another_tenants_test_arguments_are_never_reused(self, session, gateway):
        # A tested its shared tool with its own arguments; B's agent test must not replay them.
        _, tool = await published_server(session, gateway, api_key=None)
        created = await _agent(session, gateway, tool.id, scope=B)
        test = await _test(session, gateway, created.agent.id, scope=B)
        assert test.results[0].error_code == "TEST_INPUT_MISSING"
        assert test.results[0].arguments is None
        test = await _test(session, gateway, created.agent.id, scope=B, arguments={"get_usage": {"month": "2025-05"}})
        assert test.passed and test.results[0].arguments == {"month": "2025-05"}

    async def test_a_public_agent_cant_use_a_keyed_tool_on_a_private_server(self, session, gateway):
        _, tool = await published_server(session, gateway, visibility="private")
        created = await _agent(session, gateway, tool.id)  # public by default
        await _test(session, gateway, created.agent.id)
        with pytest.raises(ValidationError) as exc:
            await _approve(session, created.agent.id)
        assert exc.value.code == "TOOL_KEY_NOT_SHAREABLE"

    async def test_sharing_an_agent_with_a_keyed_tool_on_a_private_server_is_refused(self, session, gateway):
        _, tool = await published_server(session, gateway, visibility="private")
        created = await _agent(session, gateway, tool.id, visibility="private")
        await publish_agent(session, gateway, created.agent.id)
        with pytest.raises(AppError) as exc:
            await agent_service.set_agent_visibility(session, A, created.agent.id, VisibilityUpdate(visibility="public"))
        assert exc.value.code == "TOOL_KEY_NOT_SHAREABLE"

    async def test_a_public_agent_may_use_a_tool_without_a_key_on_a_private_server(self, session, gateway):
        _, tool = await published_server(session, gateway, visibility="private", api_key=None)
        created = await _agent(session, gateway, tool.id)
        assert (await publish_agent(session, gateway, created.agent.id)).status == "published"

    async def test_a_keyed_server_used_by_a_shared_agent_cant_be_made_private(self, session, gateway):
        server, tool = await published_server(session, gateway)  # public, takes a key
        created = await _agent(session, gateway, tool.id)  # public
        await publish_agent(session, gateway, created.agent.id)
        private = VisibilityUpdate(visibility="private", confirm=True)
        with pytest.raises(AppError) as exc:
            await tool_service.set_server_visibility(session, A, server.id, private)
        assert (exc.value.code, exc.value.status_code) == ("TOOL_KEY_NOT_SHAREABLE", 409)
        await agent_service.set_agent_visibility(session, A, created.agent.id, private)
        assert (await tool_service.set_server_visibility(session, A, server.id, private)).visibility == "private"

    async def test_a_private_server_used_by_a_shared_agent_cant_start_taking_a_key(self, session, gateway):
        server, tool = await published_server(session, gateway, visibility="private", api_key=None)
        created = await _agent(session, gateway, tool.id)
        await publish_agent(session, gateway, created.agent.id)
        with pytest.raises(AppError) as exc:
            await tool_service.update_server(session, A, server.id, ToolServerUpdate(auth_header="X-Api-Key"))
        assert exc.value.code == "TOOL_KEY_NOT_SHAREABLE"


class TestSharedKey:
    """A server that shares its owner's key: other tenants' calls use it when they have none of their own."""

    async def test_another_tenants_agent_uses_the_shared_owner_key(self, session, gateway):
        from app.registry.repositories.tool_repository import ToolRepository

        server, tool = await published_server(session, gateway, share_key=True)
        repo = ToolRepository(session)
        assert (await repo.credential_for(server.id, TENANT_B)).tenant_id == TENANT_A
        assert (await tool_service.get_server(session, B, server.id)).credential.owner is True
        created = await _agent(session, gateway, tool.id, scope=B)
        test = await _test(session, gateway, created.agent.id, scope=B, arguments={"get_usage": {"month": "2026-12"}})
        assert test.passed
        assert gateway.upstream.calls("tools/call")[-1]["headers"]["x-api-key"] == KEY_A

    async def test_without_a_tenant_the_owner_key_is_used(self, session, gateway):
        from app.registry.repositories.tool_repository import ToolRepository

        server, _ = await published_server(session, gateway, share_key=True)
        assert (await ToolRepository(session).credential_for(server.id, None)).tenant_id == TENANT_A

    async def test_your_own_key_comes_first(self, session, gateway):
        from app.registry.repositories.tool_repository import ToolRepository

        server, _ = await published_server(session, gateway, share_key=True)
        await tool_service.set_credential(session, B, server.id, ToolCredentialSet(api_key=KEY_B))
        assert (await ToolRepository(session).credential_for(server.id, TENANT_B)).tenant_id == TENANT_B

    async def test_without_sharing_another_tenant_has_no_key(self, session, gateway):
        from app.registry.repositories.tool_repository import ToolRepository

        server, _ = await published_server(session, gateway)
        assert await ToolRepository(session).credential_for(server.id, TENANT_B) is None
        assert (await tool_service.get_server(session, B, server.id)).credential.owner is False

    async def test_a_public_agent_may_use_a_private_server_that_shares_its_key(self, session, gateway):
        _, tool = await published_server(session, gateway, visibility="private", share_key=True)
        created = await _agent(session, gateway, tool.id)  # public
        assert (await publish_agent(session, gateway, created.agent.id)).status == "published"

    async def test_unsharing_a_private_servers_key_is_refused_while_public_agents_need_it(self, session, gateway):
        server, tool = await published_server(session, gateway, visibility="private", share_key=True)
        created = await _agent(session, gateway, tool.id)
        await publish_agent(session, gateway, created.agent.id)
        with pytest.raises(AppError) as exc:
            await tool_service.set_server_share_key(session, A, server.id, ToolServerShareKey(share_key=False))
        assert exc.value.code == "TOOL_KEY_NOT_SHAREABLE"

    async def test_sharing_needs_a_key_and_a_tenant_server(self, session, gateway):
        keyless, _ = await published_server(session, gateway, api_key=None)
        with pytest.raises(ValidationError) as exc:
            await tool_service.set_server_share_key(session, A, keyless.id, ToolServerShareKey(share_key=True))
        assert exc.value.code == "SHARE_KEY_NOT_ALLOWED"
        with pytest.raises(PydanticValidationError):
            server_body(share_key=True)  # set with its own route, which needs tools.publish

    async def test_sharing_needs_the_owners_key_stored(self, session, gateway):
        server, _ = await published_server(session, gateway)
        await tool_service.delete_credential(session, A, server.id, default=False)
        with pytest.raises(ValidationError) as exc:
            await tool_service.set_server_share_key(session, A, server.id, ToolServerShareKey(share_key=True))
        assert exc.value.code == "SHARE_KEY_NOT_ALLOWED"

    async def test_removing_the_owners_key_stops_sharing(self, session, gateway):
        server, _ = await published_server(session, gateway, share_key=True)
        await tool_service.delete_credential(session, A, server.id, default=False)
        assert (await tool_service.get_server(session, A, server.id)).share_key is False

    async def test_the_owners_key_stays_while_public_agents_need_it_shared(self, session, gateway):
        server, tool = await published_server(session, gateway, visibility="private", share_key=True)
        created = await _agent(session, gateway, tool.id)
        await publish_agent(session, gateway, created.agent.id)
        with pytest.raises(AppError) as exc:
            await tool_service.delete_credential(session, A, server.id, default=False)
        assert exc.value.code == "TOOL_KEY_NOT_SHAREABLE"
        await session.rollback()
        detail = await tool_service.get_server(session, A, server.id)
        assert (detail.share_key, detail.credential.own) == (True, True)

    async def test_a_server_that_stops_taking_a_key_stops_sharing_one(self, session, gateway):
        server, _ = await published_server(session, gateway, share_key=True)
        item = await tool_service.update_server(session, A, server.id, ToolServerUpdate(auth_header=None))
        assert item.share_key is False


class TestHardening:
    async def test_other_tenants_dont_see_who_reviewed_or_published_a_version(self, session, gateway):
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        await _test(session, gateway, created.agent.id)
        await _approve(session, created.agent.id, comment="Checked by the platform team.")
        own = await agent_service.get_agent_version(session, A, created.agent.id, 1)
        assert (own.review_comment, own.reviewed_by, own.published_by) == ("Checked by the platform team.", "user-a", "user-a")
        other = await agent_service.get_agent_version(session, B, created.agent.id, 1)
        assert (other.review_comment, other.reviewed_by, other.published_by) == (None, None, None)
        (summary,) = (await agent_service.get_agent(session, B, created.agent.id)).versions
        assert (summary.review_comment, summary.reviewed_by) == (None, None)
        (own_summary,) = (await agent_service.get_agent(session, A, created.agent.id)).versions
        assert own_summary.reviewed_by == "user-a"

    async def test_only_the_newest_version_tests_are_kept(self, session, gateway, monkeypatch):
        from app.registry.repositories.agent_repository import AgentRepository

        monkeypatch.setattr(agent_service, "TEST_LIST_LIMIT", 2)
        _, tool = await published_server(session, gateway)
        created = await _agent(session, gateway, tool.id)
        for _ in range(4):
            await _test(session, gateway, created.agent.id)
        assert len(await AgentRepository(session).list_tests(created.version.id, 100)) == 2
        assert (await publish_agent(session, gateway, created.agent.id)).status == "published"
