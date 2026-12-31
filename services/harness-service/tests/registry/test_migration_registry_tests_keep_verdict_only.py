"""Migration 008d815b36c9: test records keep the arguments and verdict, not the output.

A throwaway database at daa7fb3057c7 gets test records with stored outputs,
then is upgraded, downgraded and upgraded again.
"""

import asyncio
import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.conftest import MIGRATIONS, _create_test_db, _drop_test_db, base_settings, run_revisions

(VERDICT_ONLY,) = [m for m in MIGRATIONS if not isinstance(m, str) and m.stem.startswith("008d815b36c9")]
BEFORE = MIGRATIONS[: MIGRATIONS.index(VERDICT_ONLY)]

TOOL, AGENT, VERSION = (str(uuid.uuid4()) for _ in range(3))
OK = {"status": "ok", "content": "secret output", "truncated": False, "error_code": None, "latency_ms": 5,
      "output_errors": []}
CASES = {  # test id → (passed, stored result, error_code after the upgrade)
    "passed": (True, OK, None),
    "upstream": (False, {**OK, "status": "error", "content": "boom", "error_code": "UPSTREAM_ERROR"}, "UPSTREAM_ERROR"),
    "schema": (False, {**OK, "output_errors": ["calls: 42 is not of type 'string'"]}, "OUTPUT_SCHEMA_MISMATCH"),
}
AGENT_RESULTS = [
    {"exposed_name": "a", "tool_id": TOOL, "passed": True, "arguments": {"m": 1}, "result": OK, "error_code": None},
    {"exposed_name": "b", "tool_id": TOOL, "passed": False, "arguments": None, "result": None,
     "error_code": "TEST_INPUT_MISSING", "message": "No arguments given."},
    {"exposed_name": "c", "tool_id": TOOL, "passed": False, "arguments": {"m": 2}, "result": CASES["schema"][1],
     "error_code": None},
]
IDS = {key: str(uuid.uuid4()) for key in CASES}


def _seed(conn) -> None:
    def run(sql, **params):
        conn.execute(text(sql), params)

    server = str(uuid.uuid4())
    run("INSERT INTO tool_servers (id, tenant_id, name, source_type, config) "
        "VALUES (:id, 1, 'in.acme.crm', 'mcp_remote', '{\"endpoint_url\": \"https://up.example\"}')", id=server)
    run("INSERT INTO tools (id, tenant_id, tool_server_id, name, upstream_name, description, input_schema, "
        "definition_hash) VALUES (:id, 1, :server, 't', 't', 'd', '{}'::jsonb, :hash)",
        id=TOOL, server=server, hash="h" * 64)
    for key, (passed, result, _code) in CASES.items():
        run("INSERT INTO tool_tests (id, tool_id, tenant_id, definition_hash, arguments, passed, result) "
            "VALUES (:id, :tool, 1, :hash, '{}'::jsonb, :passed, CAST(:result AS jsonb))",
            id=IDS[key], tool=TOOL, hash="h" * 64, passed=passed, result=json.dumps(result))
    run("INSERT INTO agents (id, tenant_id, name) VALUES (:id, 1, 'a')", id=AGENT)
    run("INSERT INTO agent_versions (id, agent_id, version, spec, model_service_id) "
        "VALUES (:id, :agent, 1, '{}'::jsonb, 'svc')", id=VERSION, agent=AGENT)
    run("INSERT INTO agent_version_tests (id, agent_version_id, spec_hash, passed, results) "
        "VALUES (:id, :version, :hash, false, CAST(:results AS jsonb))",
        id=str(uuid.uuid4()), version=VERSION, hash="s" * 64, results=json.dumps(AGENT_RESULTS))


def _check_upgraded(conn) -> None:
    rows = {str(r.id): r for r in conn.execute(text("SELECT * FROM tool_tests"))}
    for key, (passed, _result, code) in CASES.items():
        assert (rows[IDS[key]].passed, rows[IDS[key]].error_code) == (passed, code), key
        assert "result" not in rows[IDS[key]]._mapping
    (results,) = conn.execute(text("SELECT results FROM agent_version_tests")).scalars()
    assert [r["exposed_name"] for r in results] == ["a", "b", "c"]  # order kept
    assert all("result" not in r for r in results)
    assert [r["error_code"] for r in results] == [None, "TEST_INPUT_MISSING", "OUTPUT_SCHEMA_MISMATCH"]
    assert results[1]["message"] == "No arguments given." and results[2]["arguments"] == {"m": 2}


def _check_downgraded(conn) -> None:
    rows = {str(r.id): r.result for r in conn.execute(text("SELECT id, result FROM tool_tests"))}
    assert rows[IDS["passed"]]["status"] == "ok" and rows[IDS["passed"]]["output_errors"] == []
    assert (rows[IDS["upstream"]]["status"], rows[IDS["upstream"]]["error_code"]) == ("error", "UPSTREAM_ERROR")
    assert rows[IDS["schema"]]["status"] == "ok" and rows[IDS["schema"]]["output_errors"]
    assert all(r["content"] == "" for r in rows.values())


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
                    (lambda c: run_revisions(c, [VERDICT_ONLY]), _check_upgraded),
                    (lambda c: run_revisions(c, [VERDICT_ONLY], downgrade=True), _check_downgraded),
                    (lambda c: run_revisions(c, [VERDICT_ONLY]), _check_upgraded),
                ):
                    await conn.run_sync(step)
                    await conn.run_sync(check)
                    await conn.commit()
        finally:
            await engine.dispose()

    asyncio.run(scenario())
