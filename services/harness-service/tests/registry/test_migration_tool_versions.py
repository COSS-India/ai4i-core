"""Migration cd32564e1034: a tool's definition moves into tool_versions.

A throwaway database at 80e52382ec8c gets tools in each status with tests and
agent bindings, then is upgraded, downgraded and upgraded again.
"""

import asyncio
import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.conftest import MIGRATIONS, _create_test_db, _drop_test_db, base_settings, run_revisions

(TOOL_VERSIONS,) = [m for m in MIGRATIONS if not isinstance(m, str) and m.stem.startswith("cd32564e1034")]
BEFORE = MIGRATIONS[: MIGRATIONS.index(TOOL_VERSIONS)]

SERVER = str(uuid.uuid4())
TOOLS = {status: str(uuid.uuid4()) for status in ("published", "draft", "review_failed", "disabled")}
AGENT, PUBLISHED_AV, DRAFT_AV = (str(uuid.uuid4()) for _ in range(3))
SCHEMA = {"type": "object", "properties": {"month": {"type": "string"}}}


def _seed(conn) -> None:
    def run(sql, **params):
        conn.execute(text(sql), params)

    run("INSERT INTO tool_servers (id, tenant_id, name, source_type, config) "
        "VALUES (:id, 1, 'in.acme.crm', 'mcp_remote', '{\"endpoint_url\": \"https://up.example\"}')", id=SERVER)
    for status, tool_id in TOOLS.items():
        run("INSERT INTO tools (id, tenant_id, tool_server_id, name, upstream_name, description, input_schema, "
            "output_schema, side_effect, definition_hash, timeout_ms, status, review_comment, published_at) "
            "VALUES (:id, 1, :server, :name, :name, 'd', CAST(:schema AS jsonb), CAST(:schema AS jsonb), 'read', "
            ":hash, 5000, CAST(:status AS tool_status), :comment, "
            "CASE WHEN :status IN ('published', 'disabled') THEN now() END)",
            id=tool_id, server=SERVER, name=f"t_{status}", schema=json.dumps(SCHEMA), hash=status.ljust(64, "0"),
            status=status, comment="Wrong month." if status == "review_failed" else None)
        run("INSERT INTO tool_tests (id, tool_id, tenant_id, definition_hash, arguments, passed) "
            "VALUES (:id, :tool, 1, :hash, '{\"month\": \"2026-12\"}', true)",
            id=str(uuid.uuid4()), tool=tool_id, hash=status.ljust(64, "0"))
    run("INSERT INTO agents (id, tenant_id, name) VALUES (:id, 1, 'ops')", id=AGENT)
    for av, number, status in ((PUBLISHED_AV, 1, "published"), (DRAFT_AV, 2, "draft")):
        run("INSERT INTO agent_versions (id, agent_id, version, spec, model_service_id, status) "
            "VALUES (:id, :agent, :n, '{}'::jsonb, 'svc', CAST(:status AS registry_version_status))",
            id=av, agent=AGENT, n=number, status=status)
    run("INSERT INTO agent_version_tests (id, agent_version_id, spec_hash, passed, results) "
        "VALUES (:id, :av, :hash, true, CAST(:results AS jsonb))",
        id=str(uuid.uuid4()), av=PUBLISHED_AV, hash="s" * 64,
        results=json.dumps([{"exposed_name": "usage", "tool_id": TOOLS["published"], "passed": True},
                            {"exposed_name": "more", "tool_id": TOOLS["draft"], "passed": False}]))
    run("ALTER TABLE agent_tools DISABLE TRIGGER trg_agent_tools_immutable")
    for av in (PUBLISHED_AV, DRAFT_AV):
        run("INSERT INTO agent_tools (agent_version_id, exposed_name, tool_id) VALUES (:av, 'usage', :tool)",
            av=av, tool=TOOLS["published"])
    run("ALTER TABLE agent_tools ENABLE TRIGGER trg_agent_tools_immutable")


def _check_upgraded(conn) -> None:
    versions = {
        str(r.tool_id): r for r in conn.execute(text("SELECT * FROM tool_versions"))
    }
    assert {status: versions[tool_id].status for status, tool_id in TOOLS.items()} == {
        "published": "published", "draft": "draft", "review_failed": "review_failed", "disabled": "retired",
    }
    published = versions[TOOLS["published"]]
    assert (published.version, published.output_schema, published.timeout_ms) == (1, SCHEMA, 5000)
    assert versions[TOOLS["review_failed"]].review_comment == "Wrong month."
    # Each test now names the version it tested.
    tests = conn.execute(text("SELECT tool_version_id FROM tool_tests")).scalars().all()
    assert {str(t) for t in tests} == {str(v.id) for v in versions.values()}
    # The published agent version stays pinned; the draft one follows the latest published.
    bindings = {
        str(r.agent_version_id): (str(r.tool_version_id), r.pin_latest)
        for r in conn.execute(text("SELECT * FROM agent_tools"))
    }
    assert bindings == {PUBLISHED_AV: (str(published.id), False), DRAFT_AV: (str(published.id), True)}
    # Stored agent test results name the version they called.
    (results,) = conn.execute(text("SELECT results FROM agent_version_tests")).scalars()
    assert [(r["exposed_name"], r["version"]) for r in results] == [("usage", 1), ("more", 1)]
    columns = set(conn.execute(text(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'tools'"
    )).scalars())
    assert columns.isdisjoint({"status", "definition_hash", "output_schema", "published_at"})


def _check_downgraded(conn) -> None:
    tools = {str(r.id): r for r in conn.execute(text("SELECT * FROM tools"))}
    assert {status: tools[tool_id].status for status, tool_id in TOOLS.items()} == {
        "published": "published", "draft": "draft", "review_failed": "review_failed", "disabled": "disabled",
    }
    assert tools[TOOLS["published"]].output_schema == SCHEMA
    bindings = {str(r.agent_version_id): str(r.tool_id) for r in conn.execute(text("SELECT * FROM agent_tools"))}
    assert bindings == {PUBLISHED_AV: TOOLS["published"], DRAFT_AV: TOOLS["published"]}
    assert conn.execute(text("SELECT count(*) FROM tool_tests WHERE tool_id IS NOT NULL")).scalar() == 4


@pytest.fixture
def database_before():
    cfg = base_settings()
    name = f"registry_migration_test_{uuid.uuid4().hex[:10]}"
    reason = asyncio.run(_create_test_db(cfg, name, BEFORE))
    if reason is not None:
        pytest.skip(reason)
    yield cfg.get_database_url().rsplit("/", 1)[0] + f"/{name}"
    asyncio.run(_drop_test_db(cfg, name))


def test_upgrade_downgrade_upgrade(database_before):
    async def scenario():
        engine = create_async_engine(database_before)
        try:
            async with engine.connect() as conn:
                await conn.run_sync(_seed)
                await conn.commit()
                for step, check in (
                    (lambda c: run_revisions(c, [TOOL_VERSIONS]), _check_upgraded),
                    (lambda c: run_revisions(c, [TOOL_VERSIONS], downgrade=True), _check_downgraded),
                    (lambda c: run_revisions(c, [TOOL_VERSIONS]), _check_upgraded),
                ):
                    await conn.run_sync(step)
                    await conn.run_sync(check)
                    await conn.commit()
        finally:
            await engine.dispose()

    asyncio.run(scenario())
