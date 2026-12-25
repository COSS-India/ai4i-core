"""Migration daa7fb3057c7 (registry review flow) on data in the shape before it.

A throwaway database is migrated to f3b8a1c6d2e7, seeded with the cases the
migration moves (keys of each kind, server visibility, tool and version
statuses, bindings with and without fixed arguments, OpenAPI documents), then
upgraded, downgraded and upgraded again.
"""

import asyncio
import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.conftest import MIGRATIONS, _create_test_db, _drop_test_db, base_settings, run_revisions

(REVIEW_FLOW,) = [m for m in MIGRATIONS if not isinstance(m, str) and m.stem.startswith("daa7fb3057c7")]
BEFORE = MIGRATIONS[: MIGRATIONS.index(REVIEW_FLOW)]

ID = {key: str(uuid.uuid4()) for key in (
    "cred_header", "cred_bearer", "cred_basic",
    "s_keyed", "s_bearer", "s_basic", "s_mixed", "s_shared", "s_openapi",
    "t_runs", "t_blocked", "t_retired", "t_draft_only", "t_public", "t_private", "t_shared", "t_doc", "t_bearer",
    "v_old", "v_runs", "v_blocked", "v_retired", "v_draft", "v_public", "v_private", "v_shared", "v_doc", "v_bearer",
    "agent", "agent_fixed", "agent_draft", "av_runs", "av_fixed", "av_draft",
)}
OPENAPI_DOC = {
    "openapi": "3.0.3",
    "info": {"title": "crm", "version": "1"},
    "paths": {"/accounts": {"get": {"operationId": "list_accounts",
                                    "parameters": [{"name": "q", "in": "query",
                                                    "schema": {"type": "string", "default": None}}]}}},
}
SCHEMA = {"type": "object", "properties": {}}


def _seed(conn) -> None:
    def run(sql, **params):
        conn.execute(text(sql), params)

    for key, kind, header, secret in (
        ("cred_header", "api_key_header", "X-Api-Key", "enc-header"),
        ("cred_bearer", "bearer", None, "enc-bearer"),
        ("cred_basic", "basic", None, "enc-basic"),
    ):
        run("INSERT INTO tool_credentials (id, tenant_id, kind, header_name, secret_enc) "
            "VALUES (:id, 1, :kind, :header, :secret)", id=ID[key], kind=kind, header=header, secret=secret)
    for key, source, cred, doc in (
        ("s_keyed", "mcp_remote", "cred_header", "null"),
        ("s_bearer", "mcp_remote", "cred_bearer", "null"),
        ("s_basic", "mcp_remote", "cred_basic", None),
        ("s_mixed", "mcp_remote", None, None),
        ("s_shared", "mcp_remote", None, None),
        ("s_openapi", "openapi", None, json.dumps(OPENAPI_DOC)),
    ):
        run("INSERT INTO tool_servers (id, tenant_id, name, source_type, endpoint_url, openapi_doc, credential_id, "
            "protocol_version) VALUES (:id, 1, :name, :source, 'https://up.example/mcp', CAST(:doc AS jsonb), :cred, "
            "'2025-06-18')", id=ID[key], name=f"in.acme.{key}", source=source, doc=doc,
            cred=ID[cred] if cred else None)
    for key, server, status, visibility in (
        ("t_runs", "s_keyed", "active", "private"),
        ("t_blocked", "s_keyed", "blocked", "private"),
        ("t_retired", "s_keyed", "retired", "private"),
        ("t_draft_only", "s_keyed", "active", "private"),
        ("t_public", "s_mixed", "active", "public"),
        ("t_private", "s_mixed", "active", "private"),
        ("t_shared", "s_shared", "active", "public"),
        ("t_doc", "s_openapi", "active", "private"),
        ("t_bearer", "s_bearer", "active", "private"),
    ):
        run("INSERT INTO tools (id, tenant_id, tool_server_id, name, status, visibility) "
            "VALUES (:id, 1, :server, :name, :status, :visibility)",
            id=ID[key], server=ID[server], name=key, status=status, visibility=visibility)
    for key, tool, version, status, side_effect in (
        ("v_old", "t_runs", 1, "deprecated", "read"),
        ("v_runs", "t_runs", 2, "published", "write"),
        ("v_blocked", "t_blocked", 1, "published", "read"),
        ("v_retired", "t_retired", 1, "published", "read"),
        ("v_draft", "t_draft_only", 1, "draft", "read"),
        ("v_public", "t_public", 1, "published", "read"),
        ("v_private", "t_private", 1, "published", "read"),
        ("v_shared", "t_shared", 1, "published", "read"),
        ("v_doc", "t_doc", 1, "published", "read"),
        ("v_bearer", "t_bearer", 1, "published", "read"),
    ):
        run("INSERT INTO tool_versions (id, tool_id, version, upstream_name, description, input_schema, side_effect, "
            "definition_hash, status, published_at) VALUES (:id, :tool, :version, :name, 'd', CAST(:schema AS jsonb), "
            ":side_effect, :hash, CAST(:status AS registry_version_status), "
            "CASE WHEN CAST(:status AS registry_version_status) <> 'draft' THEN now() END)",
            id=ID[key], tool=ID[tool], version=version, name=tool, schema=json.dumps(SCHEMA),
            side_effect=side_effect, hash=key.ljust(64, "0"), status=status)
    for agent, name in (("agent", "runs"), ("agent_fixed", "fixed"), ("agent_draft", "draft")):
        run("INSERT INTO agents (id, tenant_id, name) VALUES (:id, 1, :name)", id=ID[agent], name=name)
    for key, agent, status in (
        ("av_runs", "agent", "published"), ("av_fixed", "agent_fixed", "published"), ("av_draft", "agent_draft", "draft"),
    ):
        run("INSERT INTO agent_versions (id, agent_id, version, spec, model_service_id, status) "
            "VALUES (:id, :agent, 1, '{}'::jsonb, 'svc', :status)", id=ID[key], agent=ID[agent], status=status)
    run("ALTER TABLE agent_tool_bindings DISABLE TRIGGER trg_agent_tool_bindings_immutable")
    for version, name, tool_version, mode, fixed in (
        ("av_runs", "act", "v_runs", "never", None),
        ("av_runs", "look", "v_shared", None, None),
        ("av_fixed", "act", "v_runs", "never", '{"tenant": "a"}'),
        ("av_draft", "act", "v_runs", "never", '{"tenant": "a"}'),
    ):
        run("INSERT INTO agent_tool_bindings (agent_version_id, exposed_name, tool_version_id, approval_mode, "
            "arg_constraints) VALUES (:av, :name, :tv, :mode, CAST(:fixed AS jsonb))",
            av=ID[version], name=name, tv=ID[tool_version], mode=mode, fixed=fixed)
    run("ALTER TABLE agent_tool_bindings ENABLE TRIGGER trg_agent_tool_bindings_immutable")


def _rows(conn, sql, **params) -> dict:
    """First column → the rest (one value, or a tuple)."""
    out = {}
    for row in conn.execute(text(sql), params):
        out[str(row[0])] = row[1] if len(row) == 2 else tuple(row[1:])
    return out


def _check_upgraded(conn, again: bool = False) -> None:
    config = _rows(conn, "SELECT id, config FROM tool_servers")
    assert config[ID["s_keyed"]] == {
        "endpoint_url": "https://up.example/mcp", "protocol_version": "2025-06-18", "auth_header": "X-Api-Key",
    }
    assert config[ID["s_bearer"]]["auth_header"] == "Authorization"
    assert config[ID["s_bearer"]]["auth_scheme"] == "Bearer"
    assert config[ID["s_basic"]]["auth_scheme"] == "Basic"
    assert "auth_header" not in config[ID["s_mixed"]]
    # The OpenAPI document is kept as stored, nested nulls included.
    assert config[ID["s_openapi"]]["openapi_doc"] == OPENAPI_DOC
    assert all(None not in c.values() for c in config.values())

    keys = _rows(conn, "SELECT tool_server_id, tenant_id, api_key FROM tool_credentials")
    assert keys == {ID["s_keyed"]: (1, "enc-header"), ID["s_bearer"]: (1, "enc-bearer"), ID["s_basic"]: (1, "enc-basic")}

    # Shared only when every tool was.
    visibility = _rows(conn, "SELECT id, visibility::text FROM tool_servers")
    assert (visibility[ID["s_shared"]], visibility[ID["s_mixed"]], visibility[ID["s_keyed"]]) == (
        "public", "private", "private",
    )

    tools = _rows(conn, "SELECT id, status::text, definition_hash, side_effect::text FROM tools")
    assert tools[ID["t_runs"]] == ("published", "v_runs".ljust(64, "0"), "write")
    assert tools[ID["t_blocked"]][0] == "draft"
    assert tools[ID["t_retired"]][0] == "disabled"
    assert tools[ID["t_draft_only"]][0] == "draft"

    bindings = _rows(conn, "SELECT agent_version_id || '/' || exposed_name, tool_id FROM agent_tools")
    assert bindings[f"{ID['av_runs']}/act"] == uuid.UUID(ID["t_runs"])
    assert bindings[f"{ID['av_runs']}/look"] == uuid.UUID(ID["t_shared"])

    # Fixed arguments are gone: a published version goes back to review, a draft keeps a note.
    # After a downgrade the fixed arguments are gone and review_failed was a
    # draft, so the second upgrade finds plain drafts.
    versions = _rows(conn, "SELECT id, status::text, reviewed_by FROM agent_versions")
    assert versions[ID["av_runs"]] == ("published", None)
    note = None if again else "system:migration"
    assert versions[ID["av_fixed"]] == ("draft" if again else "review_failed", note)
    assert versions[ID["av_draft"]] == ("draft", note)

    for table in ("tool_versions", "registry_audit", "agent_tool_bindings"):
        assert conn.execute(text("SELECT to_regclass(:t)"), {"t": table}).scalar() is None


def _check_downgraded(conn) -> None:
    # Runnable again exactly when it was.
    tools = _rows(conn, "SELECT t.id, t.status::text, v.status::text FROM tools t "
                        "JOIN tool_versions v ON v.tool_id = t.id")
    assert tools[ID["t_runs"]] == ("active", "published")
    assert tools[ID["t_blocked"]] == ("active", "draft")
    assert tools[ID["t_retired"]] == ("retired", "draft")
    assert tools[ID["t_draft_only"]] == ("active", "draft")
    kinds = _rows(conn, "SELECT s.id, c.kind::text, c.header_name, c.secret_enc FROM tool_servers s "
                        "JOIN tool_credentials c ON c.id = s.credential_id")
    assert kinds == {
        ID["s_keyed"]: ("api_key_header", "X-Api-Key", "enc-header"),
        ID["s_bearer"]: ("bearer", None, "enc-bearer"),
        ID["s_basic"]: ("basic", None, "enc-basic"),
    }
    docs = _rows(conn, "SELECT id, openapi_doc FROM tool_servers WHERE source_type = 'openapi'")
    assert docs[ID["s_openapi"]] == OPENAPI_DOC
    # The earlier gateway calls a write tool only with approval_mode 'never'.
    modes = _rows(conn, "SELECT b.exposed_name, b.approval_mode::text FROM agent_tool_bindings b "
                        "WHERE b.agent_version_id = :av", av=ID["av_runs"])
    assert modes == {"act": "never", "look": None}


@pytest.fixture
def old_shape_database():
    cfg = base_settings()
    name = f"registry_migration_test_{uuid.uuid4().hex[:10]}"
    reason = asyncio.run(_create_test_db(cfg, name, BEFORE))
    if reason is not None:
        pytest.skip(reason)
    yield cfg.get_database_url().rsplit("/", 1)[0] + f"/{name}"
    asyncio.run(_drop_test_db(cfg, name))


def test_upgrade_downgrade_upgrade(old_shape_database):
    async def scenario():
        engine = create_async_engine(old_shape_database)
        try:
            async with engine.connect() as conn:
                await conn.run_sync(_seed)
                await conn.commit()
                for step, check in (
                    (lambda c: run_revisions(c, [REVIEW_FLOW]), _check_upgraded),
                    (lambda c: run_revisions(c, [REVIEW_FLOW], downgrade=True), _check_downgraded),
                    (lambda c: run_revisions(c, [REVIEW_FLOW]), lambda c: _check_upgraded(c, again=True)),
                ):
                    await conn.run_sync(step)
                    await conn.run_sync(check)
                    await conn.commit()
        finally:
            await engine.dispose()

    asyncio.run(scenario())
