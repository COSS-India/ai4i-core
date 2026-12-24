"""GET /api/v1/agents/limits, and the limits being defined once (app/core/limits.py)."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from ai4i_core.exceptions import register_exception_handlers
from app.core import limits
from app.registry.routes import limits as limits_routes
from app.runtime.limits import effective_limits


def _client() -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(limits_routes.router, prefix="/api/v1")
    return TestClient(app)


def test_limits_are_published_with_this_environments_settings(monkeypatch):
    monkeypatch.setattr(limits_routes.settings, "skill_content_max_bytes", 1000)
    monkeypatch.setattr(limits_routes.settings, "agent_max_tools", 7)
    r = _client().get("/api/v1/agents/limits", headers={"X-Tenant-ID": "1"})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["skill"] == {
        "file_max_bytes": 1000 * limits.SKILL_UPLOAD_FACTOR,
        "content_max_bytes": 1000,
        "description_max_chars": limits.SKILL_DESCRIPTION_MAX_CHARS,
    }
    assert data["agent"]["max_tools"] == 7
    assert data["tool"]["python_code_max_bytes"] == limits.PYTHON_CODE_MAX_BYTES
    assert data["tool"]["server_max_tools"] == limits.TOOL_SERVER_MAX_TOOLS
    assert data["agent"]["spec_limits"]["max_steps"] == {
        "min": limits.SPEC_LIMIT_MINIMA["max_steps"],
        "max": limits.SPEC_LIMIT_MAXIMA["max_steps"],
        "default": limits.SPEC_LIMIT_DEFAULTS["max_steps"],
    }
    assert set(data["agent"]["spec_limits"]) == set(limits.SPEC_LIMIT_DEFAULTS)
    assert data["tool"]["timeout_ms"] == {
        "min": limits.TOOL_TIMEOUT_MS_MIN, "max": limits.TOOL_TIMEOUT_MS_MAX, "default": limits.TOOL_TIMEOUT_MS_DEFAULT,
    }
    assert data["review_comment_max_chars"] == limits.REVIEW_COMMENT_MAX_CHARS


def test_limits_need_a_tenant_or_admin():
    assert _client().get("/api/v1/agents/limits").status_code == 403
    assert _client().get("/api/v1/agents/limits", headers={"X-Permission-IDS": "[1]"}).status_code == 200


def test_every_spec_limit_has_a_default_a_minimum_and_a_maximum():
    assert set(limits.SPEC_LIMIT_DEFAULTS) == set(limits.SPEC_LIMIT_MINIMA) == set(limits.SPEC_LIMIT_MAXIMA)
    for key, default in limits.SPEC_LIMIT_DEFAULTS.items():
        assert limits.SPEC_LIMIT_MINIMA[key] <= default <= limits.SPEC_LIMIT_MAXIMA[key], key


def test_the_runtime_caps_every_limit_at_the_publish_maximum():
    over = {key: maximum + 1 for key, maximum in limits.SPEC_LIMIT_MAXIMA.items()}
    assert effective_limits({"limits": over}) == limits.SPEC_LIMIT_MAXIMA


@pytest.mark.asyncio
async def test_the_database_checks_match_the_limits(session):
    rows = (await session.execute(text(
        "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint"
        " WHERE conname IN ('ck_tools_timeout_ms', 'ck_tools_max_output_bytes')"
    ))).all()
    checks = dict(rows)
    assert f">= {limits.TOOL_TIMEOUT_MS_MIN}" in checks["ck_tools_timeout_ms"]
    assert f"<= {limits.TOOL_TIMEOUT_MS_MAX}" in checks["ck_tools_timeout_ms"]
    assert f">= {limits.TOOL_MAX_OUTPUT_BYTES_MIN}" in checks["ck_tools_max_output_bytes"]
    assert f"<= {limits.TOOL_MAX_OUTPUT_BYTES_MAX}" in checks["ck_tools_max_output_bytes"]
    defaults = dict((await session.execute(text(
        "SELECT column_name, column_default FROM information_schema.columns"
        " WHERE table_name = 'tools' AND column_name IN ('timeout_ms', 'max_output_bytes')"
    ))).all())
    assert defaults == {
        "timeout_ms": str(limits.TOOL_TIMEOUT_MS_DEFAULT),
        "max_output_bytes": str(limits.TOOL_MAX_OUTPUT_BYTES_DEFAULT),
    }


@pytest.mark.asyncio
async def test_the_app_routes_limits_before_agent_ids(harness):
    r = await harness.api.get("/api/v1/agents/limits", headers=harness.headers())
    assert r.status_code == 200, r.text
    assert r.json()["data"]["agent"]["instructions_max_bytes"] == limits.INSTRUCTIONS_MAX_BYTES


@pytest.mark.asyncio
async def test_the_tools_pages_read_the_same_limits_before_tool_ids(harness):
    tools = await harness.api.get("/api/v1/tools/limits", headers=harness.headers())
    agents = await harness.api.get("/api/v1/agents/limits", headers=harness.headers())
    assert tools.status_code == 200, tools.text
    assert tools.json() == agents.json()
