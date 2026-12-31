"""Migration b82434c5a8f1: tools carry their definition again; tool_versions is dropped.

A throwaway database just before it gets tools with several versions, tests
and agent bindings, then is upgraded, downgraded and upgraded again.
"""

import asyncio
import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.conftest import MIGRATIONS, _create_test_db, _drop_test_db, base_settings, run_revisions

(SINGLE_DEFINITION,) = [m for m in MIGRATIONS if not isinstance(m, str) and m.stem.startswith("b82434c5a8f1")]
BEFORE = MIGRATIONS[: MIGRATIONS.index(SINGLE_DEFINITION)]

SERVER = str(uuid.uuid4())
# published v1 + a newer draft v2; only a deprecated version; only a retired version.
TOOLS = {kind: str(uuid.uuid4()) for kind in ("published_and_draft", "deprecated", "retired")}
VERSIONS = {
    ("published_and_draft", 1): ("published", "v1"),
    ("published_and_draft", 2): ("draft", "v2"),
    ("deprecated", 1): ("deprecated", "dep"),
    ("retired", 1): ("retired", "ret"),
}
VERSION_IDS = {key: str(uuid.uuid4()) for key in VERSIONS}
AGENT, AGENT_VERSION = str(uuid.uuid4()), str(uuid.uuid4())
SCHEMA = {"type": "object", "properties": {"month": {"type": "string"}}}


def _seed(conn) -> None:
    def run(sql, **params):
        conn.execute(text(sql), params)

    run("INSERT INTO tool_servers (id, tenant_id, name, source_type, config) "
        "VALUES (:id, 1, 'in.acme.crm', 'mcp_remote', '{\"endpoint_url\": \"https://up.example\"}')", id=SERVER)
    for kind, tool_id in TOOLS.items():
        run("INSERT INTO tools (id, tenant_id, tool_server_id, name) VALUES (:id, 1, :server, :name)",
            id=tool_id, server=SERVER, name=f"t_{kind}")
    for (kind, number), (status, description) in VERSIONS.items():
        run("INSERT INTO tool_versions (id, tool_id, version, upstream_name, description, input_schema, "
            "output_schema, side_effect, definition_hash, timeout_ms, status) "
            "VALUES (:id, :tool, :n, :name, :d, CAST(:schema AS jsonb), CAST(:schema AS jsonb), 'read', :hash, "
            "5000, CAST(:status AS registry_version_status))",
            id=VERSION_IDS[(kind, number)], tool=TOOLS[kind], n=number, name=f"t_{kind}", d=description,
            schema=json.dumps(SCHEMA), hash=description.ljust(64, "0"), status=status)
        run("INSERT INTO tool_tests (id, tool_version_id, tenant_id, definition_hash, arguments, passed) "
            "VALUES (:id, :v, 1, :hash, '{}', true)",
            id=str(uuid.uuid4()), v=VERSION_IDS[(kind, number)], hash=description.ljust(64, "0"))
    run("INSERT INTO agents (id, tenant_id, name) VALUES (:id, 1, 'ops')", id=AGENT)
    run("INSERT INTO agent_versions (id, agent_id, version, spec, model_service_id, status) "
        "VALUES (:id, :agent, 1, '{}'::jsonb, 'svc', 'published')", id=AGENT_VERSION, agent=AGENT)
    run("INSERT INTO agent_version_tests (id, agent_version_id, spec_hash, passed, results) "
        "VALUES (:id, :av, :hash, true, CAST(:results AS jsonb))",
        id=str(uuid.uuid4()), av=AGENT_VERSION, hash="s" * 64,
        results=json.dumps([{"exposed_name": "usage", "tool_id": TOOLS["published_and_draft"], "version": 1,
                             "passed": True}]))
    run("ALTER TABLE agent_tools DISABLE TRIGGER trg_agent_tools_immutable")
    run("INSERT INTO agent_tools (agent_version_id, exposed_name, tool_version_id) VALUES (:av, 'usage', :v)",
        av=AGENT_VERSION, v=VERSION_IDS[("published_and_draft", 1)])
    run("ALTER TABLE agent_tools ENABLE TRIGGER trg_agent_tools_immutable")


def _check_upgraded(conn) -> None:
    assert conn.execute(text("SELECT to_regclass('tool_versions')")).scalar() is None
    tools = {str(r.id): r for r in conn.execute(text("SELECT * FROM tools"))}
    # The version that runs wins over a newer draft; deprecated runs as published; retired is disabled.
    assert {kind: (tools[t].status, tools[t].description) for kind, t in TOOLS.items()} == {
        "published_and_draft": ("published", "v1"), "deprecated": ("published", "dep"), "retired": ("disabled", "ret"),
    }
    assert (tools[TOOLS["published_and_draft"]].output_schema, tools[TOOLS["published_and_draft"]].timeout_ms) == (
        SCHEMA, 5000,
    )
    bindings = [(str(r.agent_version_id), str(r.tool_id)) for r in conn.execute(text("SELECT * FROM agent_tools"))]
    assert bindings == [(AGENT_VERSION, TOOLS["published_and_draft"])]
    tested = conn.execute(text("SELECT tool_id, count(*) FROM tool_tests GROUP BY tool_id")).all()
    assert {str(t): n for t, n in tested} == {TOOLS["published_and_draft"]: 2, TOOLS["deprecated"]: 1, TOOLS["retired"]: 1}
    (results,) = conn.execute(text("SELECT results FROM agent_version_tests")).scalars()
    assert results == [{"exposed_name": "usage", "tool_id": TOOLS["published_and_draft"], "passed": True}]


def _check_downgraded(conn) -> None:
    versions = {str(r.tool_id): r for r in conn.execute(text("SELECT * FROM tool_versions"))}
    assert {kind: versions[t].status for kind, t in TOOLS.items()} == {
        "published_and_draft": "published", "deprecated": "published", "retired": "retired",
    }
    (binding,) = conn.execute(text("SELECT * FROM agent_tools")).all()
    assert str(binding.tool_version_id) == str(versions[TOOLS["published_and_draft"]].id)
    (results,) = conn.execute(text("SELECT results FROM agent_version_tests")).scalars()
    assert [r["version"] for r in results] == [1]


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
                    (lambda c: run_revisions(c, [SINGLE_DEFINITION]), _check_upgraded),
                    (lambda c: run_revisions(c, [SINGLE_DEFINITION], downgrade=True), _check_downgraded),
                    (lambda c: run_revisions(c, [SINGLE_DEFINITION]), _check_upgraded),
                ):
                    await conn.run_sync(step)
                    await conn.run_sync(check)
                    await conn.commit()
        finally:
            await engine.dispose()

    asyncio.run(scenario())
