"""custom_python tool servers against the database, through the real gateway:
the script's methods are registered as draft tools, tested and published like
any other tool, bound to an agent and resolved with the script for the call."""

import textwrap

import pytest
from ai4i_core.exceptions import AppError
from sqlalchemy import text

from app.registry.repositories.tool_repository import ToolRepository
from app.registry.schemas.sharing import VisibilityUpdate
from app.registry.schemas.tool import (
    ReviewBody,
    ToolCredentialSet,
    ToolServerCreate,
    ToolServerUpdate,
    ToolTestBody,
    ToolVersionUpdate,
)
from app.registry.services import agent_service, resolve, tool_service
from tests.registry.support import A, B, TENANT_A, agent_body, model_service, publish_agent, register

pytestmark = pytest.mark.asyncio

SCRIPT = textwrap.dedent(
    '''
    class Tools:
        def get_usage(self, month: str) -> dict:
            """Calls made in a month.

            :param month: The month, YYYY-MM.
            """
            return {"month": month, "calls": 7}

        def ping(self) -> str:
            """Answers pong."""
            return "pong"
    '''
)
OUTPUT_SCHEMA = {"type": "object", "properties": {"calls": {"type": "integer"}}, "required": ["calls"]}


async def _register(session, gateway, scope=A, code=SCRIPT, name="in.acme.pyusage"):
    body = ToolServerCreate(name=name, source_type="custom_python", python_code=code)
    return await tool_service.create_server(session, scope, body, gateway.discoverer)


async def _publish(session, gateway, tool_id, scope=A):
    await tool_service.update_version(session, scope, tool_id, 1, ToolVersionUpdate(output_schema=OUTPUT_SCHEMA))
    test = await tool_service.test_version(
        session, scope, tool_id, 1, ToolTestBody(arguments={"month": "2026-12"}), gateway.executor
    )
    assert test.passed, test
    return await tool_service.review_version(session, scope, tool_id, 1, ReviewBody(decision="approve"))


async def test_methods_register_as_draft_tools(session, gateway):
    server = await _register(session, gateway)
    assert server.source_type == "custom_python"
    assert server.endpoint_url is None
    assert server.auth_header is None
    assert server.python_code == SCRIPT
    assert {t.name: (t.status, t.side_effect) for t in server.tools} == {
        "get_usage": ("draft", "write"),
        "ping": ("draft", "write"),
    }


async def test_test_call_runs_the_script(session, gateway):
    server = await _register(session, gateway)
    tool = next(t for t in server.tools if t.name == "get_usage")
    test = await tool_service.test_version(
        session, A, tool.id, 1, ToolTestBody(arguments={"month": "2026-12"}), gateway.executor
    )
    assert test.passed, test
    assert test.result.content == '{"month": "2026-12", "calls": 7}'


async def test_invalid_script_is_refused_and_nothing_stored(session, gateway):
    with pytest.raises(AppError) as exc:
        await _register(session, gateway, code="class Tools:\n    def f(self):\n        return 1")
    assert exc.value.code == "INVALID_PYTHON_TOOL"
    count = (await session.execute(text("SELECT count(*) FROM tool_servers WHERE name = 'in.acme.pyusage'"))).scalar()
    assert count == 0


async def test_published_tool_resolves_with_the_script_for_an_agent(session, gateway):
    server = await _register(session, gateway)
    tool = next(t for t in server.tools if t.name == "get_usage")
    await _publish(session, gateway, tool.id)
    service_id = await model_service(session)
    created = await agent_service.create_agent(session, A, agent_body(service_id, [(tool.id, "get_usage")]))
    await publish_agent(session, gateway, created.agent.id, arguments={})
    agent = await resolve.resolve_agent(session, created.agent.id, TENANT_A, None)
    binding = await resolve.resolve_bound_tool(session, agent.agent_version_id, "get_usage", TENANT_A)
    assert binding.server.source_type == "custom_python"
    assert binding.server.python_code == SCRIPT
    assert binding.server.endpoint_url is None
    assert binding.credential is None
    outcome = await gateway.executor.call(binding, {"month": "2027-01"})
    assert outcome.response.status == "ok"
    assert outcome.response.content == '{"month": "2027-01", "calls": 7}'


async def test_other_tenants_never_see_the_script(session, gateway):
    server = await _register(session, gateway)
    tool = next(t for t in server.tools if t.name == "get_usage")
    await _publish(session, gateway, tool.id)
    await tool_service.set_server_visibility(session, A, server.id, VisibilityUpdate(visibility="public"))
    seen_by_b = await tool_service.get_server(session, B, server.id)
    assert seen_by_b.python_code is None
    assert seen_by_b.endpoint_url is None
    assert (await tool_service.get_server(session, A, server.id)).python_code == SCRIPT


async def test_refresh_re_reads_the_stored_script_without_changes(session, gateway):
    server = await _register(session, gateway)
    data = await tool_service.refresh_server(session, A, server.id, gateway.discoverer)
    assert data.changes == []
    assert data.server.version == 1


async def test_no_api_key_settings(session, gateway):
    server = await _register(session, gateway)
    with pytest.raises(AppError, match="takes no API key"):
        await tool_service.update_server(session, A, server.id, ToolServerUpdate(auth_header="X-Api-Key"))
    with pytest.raises(AppError):
        await tool_service.set_credential(session, A, server.id, ToolCredentialSet(api_key="k"))


async def test_drift_check_leaves_custom_python_servers_out(session, gateway):
    python_server = await _register(session, gateway)
    mcp_server = await register(session, gateway)
    active = {s.id for s in await ToolRepository(session).list_active_servers()}
    assert mcp_server.id in active
    assert python_server.id not in active
