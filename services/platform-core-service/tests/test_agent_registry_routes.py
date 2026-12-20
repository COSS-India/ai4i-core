"""Tool and agent registry through the HTTP routes and services, with the
repositories mocked: cross-tenant 404s, immutability of published versions,
drift blocking on refresh, publish validation failures, the internal
resolution shapes, and that no public response carries a credential.

Route modules are loaded by file path (app/routes/__init__.py imports
ai4i_core.bootstrap, which conftest doesn't stub)."""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

import ai4i_core.kafka  # noqa: F401  (internal.py → tier_service needs it)
from app.core import service_credentials_crypto as crypto
from app.core.database import get_db
from app.core.exceptions import (
    AppError,
    DuplicateEntityError,
    EntityNotFoundError,
    InsufficientPermissionsError,
    ValidationError,
)
from app.repositories.agent_registry.agent_repository import AgentRepository
from app.repositories.agent_registry.tool_repository import ToolRepository
from app.schemas.agent_registry.tool import DiscoverResult, DiscoveredTool
from app.services.agent_registry import agent_service, internal_service, tool_service
from app.services.agent_registry.hashing import definition_hash
from app.services.agent_registry.scope import CallerScope


def _load(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_tool_routes = _load("app.routes.tool_registry", "app/routes/tool_registry.py")
_agent_routes = _load("app.routes.agent_registry", "app/routes/agent_registry.py")
_internal = _load("app.routes.internal", "app/routes/internal.py")

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
TENANT_A, TENANT_B = 7, 8
SECRET = "super-secret-upstream-key"

SPEC = {
    "instructions": "Answer usage questions.",
    "graph": "react",
    "llm": {"temperature": 0.2, "max_tokens": 2048, "parallel_tool_calls": False},
    "limits": {
        "max_steps": 20,
        "max_tool_calls": 30,
        "max_input_tokens": 200000,
        "max_output_tokens": 20000,
        "max_wall_clock_s": 300,
        "max_same_call_repeats": 2,
    },
    "output": {"json_schema": None},
}


@pytest.fixture(autouse=True)
def _crypto_key():
    crypto.configure_key(base64.b64encode(os.urandom(32)).decode())
    yield
    crypto.configure_key(None)


@pytest.fixture(autouse=True)
def _no_skills_by_default(monkeypatch):
    """Agent versions in these tests have no skills; the skill tests override this."""
    monkeypatch.setattr(AgentRepository, "get_skill_bindings", AsyncMock(return_value=[]))
    monkeypatch.setattr(AgentRepository, "replace_skill_bindings", AsyncMock())


@pytest.fixture(autouse=True)
def _no_credentialed_tools_by_default(monkeypatch):
    """Bound tools in these tests hold no stored credential; the sharing tests override this."""
    monkeypatch.setattr(AgentRepository, "credentialed_tool_names", AsyncMock(return_value=[]))


def _session():
    s = MagicMock()
    s.commit = AsyncMock()
    s.rollback = AsyncMock()
    s.flush = AsyncMock()
    return s


# conftest's ai4i_core exception stubs all default to 400; these are the
# statuses the real classes carry.
_REAL_STATUS = (
    (EntityNotFoundError, 404),
    (DuplicateEntityError, 409),
    (InsufficientPermissionsError, 403),
    (ValidationError, 422),
)


def _status(exc: AppError) -> int:
    for cls, code in _REAL_STATUS:
        if isinstance(exc, cls):
            return code
    return exc.status_code


_CACHE = MagicMock(invalidate_all_versions=AsyncMock())


def _client(session=None) -> TestClient:
    app = FastAPI()
    app.include_router(_tool_routes.router)
    app.include_router(_agent_routes.router)
    app.include_router(_internal.router, prefix="/internal")
    sess = session or _session()
    app.dependency_overrides[get_db] = lambda: sess
    app.dependency_overrides[_tool_routes.get_cache_service] = lambda: _CACHE
    app.state.http_client = MagicMock()

    @app.exception_handler(AppError)
    async def _app_error(_request, exc):
        return JSONResponse(status_code=_status(exc), content={"detail": {"code": exc.code, "message": exc.message}})

    return TestClient(app, raise_server_exceptions=True)


def _headers(tenant=TENANT_A, roles="[5]"):
    h = {"X-Permission-IDS": roles, "X-User-ID": str(uuid.uuid4())}
    if tenant is not None:
        h["X-Tenant-ID"] = str(tenant)
    return h


def _server(tenant=TENANT_A, **kw):
    base = dict(
        id=uuid.uuid4(), tenant_id=tenant, name="in.acme.crm", source_type="mcp_remote",
        endpoint_url="https://crm.example", openapi_doc=None, protocol_version="2025-11-25",
        credential_id=None, status="active", created_at=NOW, updated_at=NOW,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _tool(server, name="get_usage", status="active", visibility="private"):
    return SimpleNamespace(
        id=uuid.uuid4(), tenant_id=server.tenant_id, tool_server_id=server.id, name=name, status=status,
        visibility=visibility, updated_by=None,
    )


def _tool_version(tool, version=1, status="published", description="Usage", side_effect="read"):
    d = DiscoveredTool(
        upstream_name=tool.name, description=description,
        input_schema={"type": "object", "properties": {"month": {"type": "string"}}}, side_effect=side_effect,
    )
    return SimpleNamespace(
        id=uuid.uuid4(), tool_id=tool.id, version=version, upstream_name=d.upstream_name,
        description=d.description, input_schema=d.input_schema, output_schema=None, http_binding=None,
        side_effect=side_effect, definition_hash=definition_hash(d.definition()), timeout_ms=30000,
        max_output_bytes=32768, status=status, published_at=NOW if status != "draft" else None,
        published_by=None, created_at=NOW,
    )


def _agent(tenant=TENANT_A, status="active", visibility="private"):
    return SimpleNamespace(
        id=uuid.uuid4(), tenant_id=tenant, name="usage-helper", status=status, visibility=visibility,
        created_at=NOW, updated_at=NOW,
    )


def _agent_version(agent, version=1, status="draft", spec_hash=None):
    return SimpleNamespace(
        id=uuid.uuid4(), agent_id=agent.id, version=version, spec=SPEC, model_service_id="svc-llm",
        spec_hash=spec_hash, status=status, published_at=None, published_by=None, created_at=NOW, updated_at=NOW,
    )


def _binding(av, tv, exposed_name="get_usage", approval_mode=None):
    return SimpleNamespace(
        agent_version_id=av.id, tool_version_id=tv.id, exposed_name=exposed_name,
        approval_mode=approval_mode, arg_constraints={"tenant_id": 7},
    )


def _no_secret(payload) -> None:
    text = json.dumps(payload)
    assert SECRET not in text
    assert "secret" not in text


# ── tenant isolation: another tenant's id is 404 ────────────────────────────


class TestTenantIsolation:
    def test_get_other_tenants_tool_server_is_404(self, monkeypatch):
        monkeypatch.setattr(ToolRepository, "get_server", AsyncMock(return_value=_server(tenant=TENANT_B)))
        r = _client().get(f"/tool-servers/{uuid.uuid4()}", headers=_headers())
        assert r.status_code == 404

    def test_global_tool_server_is_visible(self, monkeypatch):
        server = _server(tenant=None)
        monkeypatch.setattr(ToolRepository, "get_server", AsyncMock(return_value=server))
        monkeypatch.setattr(ToolRepository, "list_tools", AsyncMock(return_value=[]))
        r = _client().get(f"/tool-servers/{server.id}", headers=_headers())
        assert r.status_code == 200
        assert r.json()["data"]["tenant_id"] is None

    def test_tenant_admin_cannot_change_global_server(self, monkeypatch):
        monkeypatch.setattr(ToolRepository, "get_server", AsyncMock(return_value=_server(tenant=None)))
        r = _client().patch(f"/tool-servers/{uuid.uuid4()}", json={"status": "suspended"}, headers=_headers())
        assert r.status_code == 403

    def test_refresh_other_tenants_server_is_404(self, monkeypatch):
        monkeypatch.setattr(ToolRepository, "get_server", AsyncMock(return_value=_server(tenant=TENANT_B)))
        r = _client().post(f"/tool-servers/{uuid.uuid4()}/refresh", headers=_headers())
        assert r.status_code == 404

    def test_tool_versions_of_other_tenant_is_404(self, monkeypatch):
        monkeypatch.setattr(ToolRepository, "get_tool", AsyncMock(return_value=_tool(_server(tenant=TENANT_B))))
        r = _client().get(f"/tools/{uuid.uuid4()}/versions", headers=_headers())
        assert r.status_code == 404

    def test_publish_other_tenants_tool_is_404(self, monkeypatch):
        monkeypatch.setattr(ToolRepository, "get_tool", AsyncMock(return_value=_tool(_server(tenant=TENANT_B))))
        r = _client().post(f"/tools/{uuid.uuid4()}/versions/1/publish", headers=_headers())
        assert r.status_code == 404

    @pytest.mark.parametrize(
        "method, path, body",
        [
            ("get", "/agents/{id}", None),
            ("patch", "/agents/{id}", {"status": "suspended"}),
            ("get", "/agents/{id}/versions/1", None),
            ("put", "/agents/{id}/versions/1", {"model_service_id": "svc", "spec": SPEC, "bindings": []}),
            ("post", "/agents/{id}/versions", {"from_version": 1}),
            ("post", "/agents/{id}/versions/1/publish", None),
        ],
    )
    def test_every_agent_route_hides_other_tenants_agent(self, monkeypatch, method, path, body):
        agent = _agent(tenant=TENANT_B)
        monkeypatch.setattr(AgentRepository, "get_agent", AsyncMock(return_value=agent))
        kwargs = {"headers": _headers()}
        if body is not None:
            kwargs["json"] = body
        r = getattr(_client(), method)(path.format(id=agent.id), **kwargs)
        assert r.status_code == 404

    def test_admin_without_tenant_lists_only_shared_agents(self, monkeypatch):
        page_ids = AsyncMock(return_value=([], False))
        monkeypatch.setattr(AgentRepository, "page_agent_ids", page_ids)
        r = _client().get("/agents", headers=_headers(tenant=None, roles="[1]"))
        assert r.status_code == 200
        assert r.json()["data"] == {"items": [], "next_cursor": None}
        assert page_ids.await_args.args[0] is None

    def test_binding_another_tenants_tool_version_is_404(self, monkeypatch):
        other_tool = _tool(_server(tenant=TENANT_B))
        tv = _tool_version(other_tool)
        monkeypatch.setattr(AgentRepository, "get_agent_by_name", AsyncMock(return_value=None))
        monkeypatch.setattr(
            AgentRepository, "tool_versions_with_tools", AsyncMock(return_value={tv.id: (tv, other_tool)})
        )
        body = {
            "name": "usage-helper", "model_service_id": "svc", "spec": SPEC,
            "bindings": [{"tool_version_id": str(tv.id), "exposed_name": "get_usage"}],
        }
        r = _client().post("/agents", json=body, headers=_headers())
        assert r.status_code == 404

    def test_reads_need_tenant_or_admin(self):
        r = _client().get("/tool-servers", headers=_headers(tenant=None, roles="[2]"))
        assert r.status_code == 403

    def test_writes_need_admin_or_tenant_admin(self):
        r = _client().post(
            "/tool-credentials", json={"kind": "bearer", "secret": SECRET}, headers=_headers(roles="[2]")
        )
        assert r.status_code == 403


# ── immutability of published versions ──────────────────────────────────────


class TestPublishedImmutability:
    def test_put_on_published_agent_version_is_409(self, monkeypatch):
        agent = _agent()
        av = _agent_version(agent, status="published", spec_hash="h")
        monkeypatch.setattr(AgentRepository, "get_agent", AsyncMock(return_value=agent))
        monkeypatch.setattr(AgentRepository, "get_version", AsyncMock(return_value=av))
        monkeypatch.setattr(AgentRepository, "tool_versions_with_tools", AsyncMock(return_value={}))
        session = _session()
        r = _client(session).put(
            f"/agents/{agent.id}/versions/1",
            json={"model_service_id": "other", "spec": SPEC, "bindings": []},
            headers=_headers(),
        )
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "VERSION_IMMUTABLE"
        assert av.model_service_id == "svc-llm"
        session.execute.assert_not_called()  # bindings never touched
        session.commit.assert_not_called()

    @pytest.mark.parametrize("status", ["published", "deprecated", "retired"])
    def test_republish_agent_version_is_409(self, monkeypatch, status):
        agent = _agent()
        monkeypatch.setattr(AgentRepository, "get_agent", AsyncMock(return_value=agent))
        monkeypatch.setattr(AgentRepository, "get_version", AsyncMock(return_value=_agent_version(agent, status=status)))
        r = _client().post(f"/agents/{agent.id}/versions/1/publish", headers=_headers())
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "VERSION_IMMUTABLE"

    def test_republish_tool_version_is_409(self, monkeypatch):
        tool = _tool(_server())
        monkeypatch.setattr(ToolRepository, "get_tool", AsyncMock(return_value=tool))
        monkeypatch.setattr(ToolRepository, "get_version", AsyncMock(return_value=_tool_version(tool)))
        session = _session()
        r = _client(session).post(f"/tools/{tool.id}/versions/1/publish", headers=_headers())
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "VERSION_IMMUTABLE"
        session.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_repository_refuses_non_draft_edits(self):
        repo = AgentRepository(_session())
        row = _agent_version(_agent(), status="published")
        with pytest.raises(AppError) as exc:
            await repo.update_draft(row, spec={}, model_service_id="x", actor=None)
        assert exc.value.code == "VERSION_IMMUTABLE"
        with pytest.raises(AppError):
            await repo.replace_bindings(row, [], None)
        with pytest.raises(AppError):
            await repo.publish_version(row, "h", None)
        repository = ToolRepository(_session())
        version = _tool_version(_tool(_server()))
        with pytest.raises(AppError):
            await repository.publish_version(version, None)

    def test_publishing_older_draft_of_blocked_tool_is_409(self, monkeypatch):
        tool = _tool(_server(), status="blocked")
        monkeypatch.setattr(ToolRepository, "get_tool", AsyncMock(return_value=tool))
        monkeypatch.setattr(ToolRepository, "get_version", AsyncMock(return_value=_tool_version(tool, 2, "draft")))
        monkeypatch.setattr(ToolRepository, "latest_version_number", AsyncMock(return_value=3))
        r = _client().post(f"/tools/{tool.id}/versions/2/publish", headers=_headers())
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "TOOL_VERSION_SUPERSEDED"

    def test_publishing_latest_draft_unblocks(self, monkeypatch):
        tool = _tool(_server(), status="blocked")
        row = _tool_version(tool, 3, "draft")
        monkeypatch.setattr(ToolRepository, "get_tool", AsyncMock(return_value=tool))
        monkeypatch.setattr(ToolRepository, "get_version", AsyncMock(return_value=row))
        monkeypatch.setattr(ToolRepository, "latest_version_number", AsyncMock(return_value=3))
        audit = AsyncMock()
        monkeypatch.setattr(tool_service.RegistryAuditRepository, "record", audit)
        r = _client().post(f"/tools/{tool.id}/versions/3/publish", headers=_headers())
        assert r.status_code == 200
        assert r.json()["data"]["status"] == "published"
        assert r.json()["data"]["input_schema"] == row.input_schema
        assert tool.status == "active"
        assert [c.kwargs["action"] for c in audit.await_args_list] == ["publish", "unblock"]


# ── drift on refresh ────────────────────────────────────────────────────────


class TestRefreshDrift:
    def _setup(self, monkeypatch, discovered):
        server = _server()
        kept, gone = _tool(server, "get_usage"), _tool(server, "old_tool")
        versions = {kept.id: [_tool_version(kept)], gone.id: [_tool_version(gone)]}
        monkeypatch.setattr(ToolRepository, "get_server", AsyncMock(return_value=server))
        monkeypatch.setattr(ToolRepository, "list_tools", AsyncMock(return_value=[kept, gone]))
        monkeypatch.setattr(ToolRepository, "versions_by_tool", AsyncMock(return_value=versions))
        added = []

        async def _add(_self, row):
            if getattr(row, "id", None) is None:
                row.id = uuid.uuid4()
            added.append(row)

        monkeypatch.setattr(ToolRepository, "add", _add)
        audit = AsyncMock()
        monkeypatch.setattr(tool_service.RegistryAuditRepository, "record", audit)
        monkeypatch.setattr(
            tool_service.tool_gateway_client,
            "discover",
            AsyncMock(return_value=DiscoverResult(protocol_version="2025-11-25", tools=discovered)),
        )
        return server, kept, gone, added, audit

    def test_changed_and_removed_tools_are_blocked_and_audited(self, monkeypatch):
        changed = DiscoveredTool(
            upstream_name="get_usage", description="Usage, now with costs",
            input_schema={"type": "object", "properties": {"month": {"type": "string"}}}, side_effect="read",
        )
        server, kept, gone, added, audit = self._setup(monkeypatch, [changed])
        session = _session()
        r = _client(session).post(f"/tool-servers/{server.id}/refresh", headers=_headers())

        assert r.status_code == 200
        data = r.json()["data"]
        assert {(b["name"], b["reason"]) for b in data["blocked"]} == {
            ("get_usage", "definition_changed"),
            ("old_tool", "removed_upstream"),
        }
        assert data["new_versions"] == [{"tool_id": str(kept.id), "name": "get_usage", "version": 2}]
        assert kept.status == "blocked"
        assert gone.status == "blocked"
        assert len(added) == 1
        assert added[0].status == "draft"
        assert added[0].version == 2
        block_rows = [c.kwargs for c in audit.await_args_list if c.kwargs["action"] == "block"]
        assert {row["entity_id"] for row in block_rows} == {kept.id, gone.id}
        session.commit.assert_awaited_once()

    def test_unchanged_upstream_blocks_nothing(self, monkeypatch):
        same = DiscoveredTool(
            upstream_name="get_usage", description="Usage",
            input_schema={"type": "object", "properties": {"month": {"type": "string"}}}, side_effect="read",
        )
        same_old = DiscoveredTool(
            upstream_name="old_tool", description="Usage",
            input_schema={"type": "object", "properties": {"month": {"type": "string"}}}, side_effect="read",
        )
        server, kept, gone, added, audit = self._setup(monkeypatch, [same, same_old])
        r = _client().post(f"/tool-servers/{server.id}/refresh", headers=_headers())
        assert r.status_code == 200
        assert r.json()["data"]["blocked"] == []
        assert r.json()["data"]["new_versions"] == []
        assert kept.status == "active"
        assert added == []

    def test_gateway_discovery_error_passes_through(self, monkeypatch):
        server = _server()
        monkeypatch.setattr(ToolRepository, "get_server", AsyncMock(return_value=server))
        monkeypatch.setattr(
            tool_service.tool_gateway_client,
            "discover",
            AsyncMock(side_effect=AppError("blocked address", code="EGRESS_DENIED", status_code=422)),
        )
        r = _client().post(f"/tool-servers/{server.id}/refresh", headers=_headers())
        assert r.status_code == 422
        assert r.json()["detail"]["code"] == "EGRESS_DENIED"


# ── agent publish validation through the route ──────────────────────────────


class TestAgentPublish:
    def _setup(self, monkeypatch, *, tool_tenant=TENANT_A, tv_status="published", side_effect="read",
               approval_mode=None, supports_tools=True, service_published=True):
        agent = _agent()
        av = _agent_version(agent)
        tool = _tool(_server(tenant=tool_tenant))
        tv = _tool_version(tool, status=tv_status, side_effect=side_effect)
        monkeypatch.setattr(AgentRepository, "get_agent", AsyncMock(return_value=agent))
        monkeypatch.setattr(AgentRepository, "get_version", AsyncMock(return_value=av))
        monkeypatch.setattr(AgentRepository, "get_bindings", AsyncMock(return_value=[_binding(av, tv, approval_mode=approval_mode)]))
        monkeypatch.setattr(AgentRepository, "tool_versions_with_tools", AsyncMock(return_value={tv.id: (tv, tool)}))
        monkeypatch.setattr(
            AgentRepository,
            "model_service_capability",
            AsyncMock(return_value=(
                SimpleNamespace(is_published=service_published),
                SimpleNamespace(supports_tools=supports_tools, supports_parallel_tool_calls=False),
            )),
        )
        monkeypatch.setattr(agent_service.RegistryAuditRepository, "record", AsyncMock())
        return agent, av

    @pytest.mark.parametrize(
        "kw, code",
        [
            ({"supports_tools": False}, "MODEL_NOT_TOOL_CAPABLE"),
            ({"service_published": False}, "MODEL_SERVICE_NOT_PUBLISHED"),
            ({"tv_status": "draft"}, "TOOL_VERSION_NOT_PUBLISHED"),
            ({"tool_tenant": TENANT_B}, "TOOL_VERSION_NOT_FOUND"),
            ({"side_effect": "write"}, "WRITE_TOOL_APPROVAL_REQUIRED"),
        ],
    )
    def test_publish_rejections(self, monkeypatch, kw, code):
        agent, av = self._setup(monkeypatch, **kw)
        session = _session()
        r = _client(session).post(f"/agents/{agent.id}/versions/1/publish", headers=_headers())
        assert r.status_code == 422
        assert r.json()["detail"]["code"] == code
        assert av.status == "draft"
        assert av.spec_hash is None
        session.commit.assert_not_called()

    def test_missing_model_service(self, monkeypatch):
        agent, _ = self._setup(monkeypatch)
        monkeypatch.setattr(AgentRepository, "model_service_capability", AsyncMock(return_value=None))
        r = _client().post(f"/agents/{agent.id}/versions/1/publish", headers=_headers())
        assert r.status_code == 422
        assert r.json()["detail"]["code"] == "MODEL_SERVICE_NOT_FOUND"

    def test_valid_publish_freezes_with_spec_hash(self, monkeypatch):
        agent, av = self._setup(monkeypatch, side_effect="write", approval_mode="never")
        r = _client().post(f"/agents/{agent.id}/versions/1/publish", headers=_headers())
        assert r.status_code == 200
        assert av.status == "published"
        assert len(av.spec_hash) == 64
        assert r.json()["data"]["spec_hash"] == av.spec_hash


# ── internal resolution shapes ──────────────────────────────────────────────

_RESOLVED_KEYS = {
    "agent_id", "tenant_id", "name", "status", "agent_version_id", "version", "spec", "spec_hash",
    "model_service_id", "supports_parallel_tool_calls", "tools", "skills",
}
_TOOL_KEYS = {
    "agent_id", "agent_status", "agent_version_status", "tool_version_id", "tool_id", "tool_status",
    "tool_version_status", "upstream_name", "input_schema", "output_schema", "http_binding", "side_effect",
    "timeout_ms", "max_output_bytes", "approval_mode", "arg_constraints", "server", "credential",
}


class TestInternalResolution:
    @pytest.fixture(autouse=True)
    def _secret(self, monkeypatch):
        monkeypatch.setattr(_internal.settings, "internal_service_shared_secret", "tok")

    def _resolved_setup(self, monkeypatch, agent_tenant=TENANT_A):
        agent = _agent(tenant=agent_tenant)
        av = _agent_version(agent, version=3, status="published", spec_hash="a" * 64)
        tool = _tool(_server())
        tv = _tool_version(tool)
        monkeypatch.setattr(AgentRepository, "get_agent", AsyncMock(return_value=agent))
        monkeypatch.setattr(AgentRepository, "latest_published_version", AsyncMock(return_value=av))
        monkeypatch.setattr(AgentRepository, "get_bindings", AsyncMock(return_value=[_binding(av, tv)]))
        monkeypatch.setattr(AgentRepository, "tool_versions_with_tools", AsyncMock(return_value={tv.id: (tv, tool)}))
        monkeypatch.setattr(
            AgentRepository,
            "model_service_capability",
            AsyncMock(return_value=(SimpleNamespace(), SimpleNamespace(supports_parallel_tool_calls=True))),
        )
        return agent, av, tv

    def test_resolved_agent_shape(self, monkeypatch):
        agent, av, tv = self._resolved_setup(monkeypatch)
        r = _client().get(
            f"/internal/agents/{agent.id}/resolved", params={"tenant_id": TENANT_A},
            headers={"X-Internal-Service-Token": "tok"},
        )
        assert r.status_code == 200
        body = r.json()
        assert set(body) == _RESOLVED_KEYS
        assert body["agent_version_id"] == str(av.id)
        assert body["version"] == 3
        assert body["supports_parallel_tool_calls"] is True
        assert body["tools"] == [
            {"exposed_name": "get_usage", "description": "Usage", "input_schema": tv.input_schema, "side_effect": "read"}
        ]
        assert body["skills"] == []
        _no_secret(body)

    def test_resolved_agent_other_tenant_is_404(self, monkeypatch):
        agent, _, _ = self._resolved_setup(monkeypatch, agent_tenant=TENANT_B)
        r = _client().get(
            f"/internal/agents/{agent.id}/resolved", params={"tenant_id": TENANT_A},
            headers={"X-Internal-Service-Token": "tok"},
        )
        assert r.status_code == 404

    def test_resolved_agent_without_published_version_is_404(self, monkeypatch):
        agent, _, _ = self._resolved_setup(monkeypatch)
        monkeypatch.setattr(AgentRepository, "latest_published_version", AsyncMock(return_value=None))
        r = _client().get(
            f"/internal/agents/{agent.id}/resolved", params={"tenant_id": TENANT_A},
            headers={"X-Internal-Service-Token": "tok"},
        )
        assert r.status_code == 404

    @pytest.mark.asyncio
    async def test_explicit_draft_version_is_not_resolvable(self, monkeypatch):
        agent, _, _ = self._resolved_setup(monkeypatch)
        monkeypatch.setattr(AgentRepository, "get_version", AsyncMock(return_value=_agent_version(agent, status="draft")))
        session = _session()
        with pytest.raises(EntityNotFoundError):
            await internal_service.resolve_agent(session, agent.id, TENANT_A, 1)

    @pytest.mark.asyncio
    async def test_explicit_retired_version_is_not_resolvable(self, monkeypatch):
        agent, _, _ = self._resolved_setup(monkeypatch)
        retired = _agent_version(agent, version=2, status="retired", spec_hash="a" * 64)
        monkeypatch.setattr(AgentRepository, "get_version", AsyncMock(return_value=retired))
        session = _session()
        with pytest.raises(EntityNotFoundError):
            await internal_service.resolve_agent(session, agent.id, TENANT_A, 2)

    @pytest.mark.asyncio
    async def test_explicit_deprecated_version_still_resolves(self, monkeypatch):
        agent, _, _ = self._resolved_setup(monkeypatch)
        deprecated = _agent_version(agent, version=2, status="deprecated", spec_hash="a" * 64)
        monkeypatch.setattr(AgentRepository, "get_version", AsyncMock(return_value=deprecated))
        resolved = await internal_service.resolve_agent(_session(), agent.id, TENANT_A, 2)
        assert resolved.version == 2

    def test_internal_routes_need_the_service_token(self):
        r = _client().get(f"/internal/agents/{uuid.uuid4()}/resolved", params={"tenant_id": 1})
        assert r.status_code == 403
        r = _client().get(
            f"/internal/agent-versions/{uuid.uuid4()}/tools/x", params={"tenant_id": 1},
            headers={"X-Internal-Service-Token": "wrong"},
        )
        assert r.status_code == 403

    def _tool_setup(self, monkeypatch, agent_tenant=TENANT_A, binding=True, with_cred=True):
        agent = _agent(tenant=agent_tenant)
        av = _agent_version(agent, status="published")
        server = _server()
        tool = _tool(server)
        tv = _tool_version(tool)
        cred = SimpleNamespace(
            id=uuid.uuid4(), kind="api_key_header", header_name="X-Api-Key",
            secret_enc=crypto.encrypt(SECRET, crypto.TOOL_CREDENTIAL_CONTEXT),
        ) if with_cred else None
        monkeypatch.setattr(AgentRepository, "get_version_by_id", AsyncMock(return_value=av))
        monkeypatch.setattr(AgentRepository, "get_agent", AsyncMock(return_value=agent))
        monkeypatch.setattr(
            AgentRepository, "get_binding",
            AsyncMock(return_value=_binding(av, tv, approval_mode="never") if binding else None),
        )
        monkeypatch.setattr(AgentRepository, "bound_tool_chain", AsyncMock(return_value=(tv, tool, server, cred)))
        return av, tv, tool, server

    def test_bound_tool_shape_with_plaintext_credential(self, monkeypatch):
        av, tv, tool, server = self._tool_setup(monkeypatch)
        r = _client().get(
            f"/internal/agent-versions/{av.id}/tools/get_usage", params={"tenant_id": TENANT_A},
            headers={"X-Internal-Service-Token": "tok"},
        )
        assert r.status_code == 200
        body = r.json()
        assert set(body) == _TOOL_KEYS
        assert body["server"] == {
            "id": str(server.id), "status": "active", "source_type": "mcp_remote",
            "endpoint_url": "https://crm.example", "protocol_version": "2025-11-25",
        }
        assert body["credential"] == {"kind": "api_key_header", "header_name": "X-Api-Key", "secret": SECRET}
        assert body["approval_mode"] == "never"
        assert body["arg_constraints"] == {"tenant_id": 7}
        assert (body["timeout_ms"], body["max_output_bytes"]) == (30000, 32768)
        assert body["tool_version_status"] == "published"
        assert body["agent_version_status"] == "published"

    def test_bound_tool_without_credential(self, monkeypatch):
        av, *_ = self._tool_setup(monkeypatch, with_cred=False)
        r = _client().get(
            f"/internal/agent-versions/{av.id}/tools/get_usage", params={"tenant_id": TENANT_A},
            headers={"X-Internal-Service-Token": "tok"},
        )
        assert r.status_code == 200
        assert r.json()["credential"] is None

    @pytest.mark.parametrize("kw", [{"agent_tenant": TENANT_B}, {"binding": False}])
    def test_bound_tool_404s(self, monkeypatch, kw):
        av, *_ = self._tool_setup(monkeypatch, **kw)
        r = _client().get(
            f"/internal/agent-versions/{av.id}/tools/get_usage", params={"tenant_id": TENANT_A},
            headers={"X-Internal-Service-Token": "tok"},
        )
        assert r.status_code == 404


    def _get_bound(self, av, tenant=TENANT_A):
        return _client().get(
            f"/internal/agent-versions/{av.id}/tools/get_usage", params={"tenant_id": tenant},
            headers={"X-Internal-Service-Token": "tok"},
        )

    def test_another_tenants_public_agent_runs_with_its_owners_tool(self, monkeypatch):
        av, _tv, tool, _server = self._tool_setup(monkeypatch, agent_tenant=TENANT_B, with_cred=False)
        agent = AgentRepository.get_agent.return_value
        agent.visibility = "public"
        tool.tenant_id = TENANT_B  # private to B, used through B's public agent
        r = self._get_bound(av, tenant=TENANT_A)
        assert r.status_code == 200
        assert r.json()["credential"] is None

    def test_a_stored_credential_is_never_used_for_another_tenant(self, monkeypatch):
        av, _tv, tool, _server = self._tool_setup(monkeypatch, agent_tenant=TENANT_B)
        AgentRepository.get_agent.return_value.visibility = "public"
        tool.tenant_id = TENANT_B
        r = self._get_bound(av, tenant=TENANT_A)
        assert r.status_code == 403
        assert r.json()["detail"]["code"] == "TOOL_NOT_SHARED"
        _no_secret(r.json())

    def test_a_tool_no_longer_shared_is_403_not_404(self, monkeypatch):
        av, _tv, tool, _server = self._tool_setup(monkeypatch, with_cred=False)
        tool.tenant_id = TENANT_B  # bound while public, private now
        r = self._get_bound(av)
        assert r.status_code == 403
        assert r.json()["detail"]["code"] == "TOOL_NOT_SHARED"


class TestSharingRoutes:
    @pytest.mark.parametrize("query", ["owner=bogus", "limit=0", "limit=201", "q=" + "x" * 129])
    @pytest.mark.parametrize("path", ["/tools", "/agents", "/tool-versions"])
    def test_list_parameters_are_validated(self, path, query):
        assert _client().get(f"{path}?{query}", headers=_headers()).status_code == 422

    @pytest.mark.parametrize("path", ["/tools", "/agents"])
    def test_every_tenant_is_admin_only(self, monkeypatch, path):
        monkeypatch.setattr(ToolRepository, "page_tool_ids", AsyncMock(return_value=([], False)))
        monkeypatch.setattr(AgentRepository, "page_agent_ids", AsyncMock(return_value=([], False)))
        assert _client().get(f"{path}?owner=every", headers=_headers()).status_code == 403
        assert _client().get(f"{path}?owner=every", headers=_headers(roles="[1]")).status_code == 200

    def test_tenant_filter_needs_owner_every(self):
        r = _client().get("/tools?tenant_id=7", headers=_headers(roles="[1]"))
        assert r.status_code == 422

    def test_a_bad_cursor_is_422(self):
        r = _client().get("/tools?cursor=not-a-cursor", headers=_headers())
        assert r.status_code == 422
        assert r.json()["detail"]["code"] == "INVALID_CURSOR"

    @pytest.mark.parametrize("body", [
        {"visibility": "everyone"},
        {"visibility": "private", "confirm": "yes"},
        {"visibility": "public", "extra": 1},
        {},
    ])
    @pytest.mark.parametrize("path", ["/tools/{id}/visibility", "/agents/{id}/visibility"])
    def test_visibility_body_is_validated(self, path, body):
        r = _client().patch(path.format(id=uuid.uuid4()), json=body, headers=_headers())
        assert r.status_code == 422

    def test_making_a_tool_public_locks_the_server_before_the_tool(self, monkeypatch):
        """refresh_server and update_server lock server → tool; the opposite
        order here deadlocks against a refresh (both sides wait on each other)."""
        server = _server()
        tool = _tool(server)
        calls = []

        async def get_server(_self, server_id, *, for_update=False, for_share=False):
            calls.append(("server", for_update, for_share))
            return server

        async def get_tool(_self, tool_id, *, for_update=False):
            calls.append(("tool", for_update))
            return tool

        monkeypatch.setattr(ToolRepository, "get_server", get_server)
        monkeypatch.setattr(ToolRepository, "get_tool", get_tool)
        monkeypatch.setattr(ToolRepository, "has_published_version", AsyncMock(return_value=True))
        monkeypatch.setattr(ToolRepository, "set_tool_visibility", AsyncMock())
        monkeypatch.setattr(tool_service.RegistryAuditRepository, "record", AsyncMock())
        r = _client().patch(f"/tools/{tool.id}/visibility", json={"visibility": "public"}, headers=_headers())
        assert r.status_code == 200, r.text
        locked = [c for c in calls if c[0] == "server" and c[2] or c[0] == "tool" and c[1]]
        assert locked == [("server", False, True), ("tool", True)]

    def test_tool_catalog_returns_the_page_and_cursor(self, monkeypatch):
        server = _server(tenant=TENANT_B)
        tool = _tool(server, visibility="public")
        tv = _tool_version(tool)
        monkeypatch.setattr(
            ToolRepository, "page_tool_ids", AsyncMock(return_value=([(tool.id, tool.name)], True))
        )
        monkeypatch.setattr(ToolRepository, "tools_with_servers", AsyncMock(return_value=[(tool, server)]))
        monkeypatch.setattr(ToolRepository, "versions_by_tool", AsyncMock(return_value={tool.id: [tv]}))
        r = _client().get("/tools?owner=shared&limit=1", headers=_headers())
        assert r.status_code == 200
        data = r.json()["data"]
        (item,) = data["items"]
        assert (item["owned"], item["visibility"], item["credential_attached"]) == (False, "public", None)
        assert item["tool_server"] == {
            "id": str(server.id), "name": "in.acme.crm", "source_type": "mcp_remote",
            "endpoint_url": "https://crm.example",
        }
        assert data["next_cursor"]
        r2 = _client().get(f"/tools?cursor={data['next_cursor']}", headers=_headers())
        page = ToolRepository.page_tool_ids.await_args.args[1]
        assert r2.status_code == 200 and page.after == ("get_usage", tool.id)


# ── credentials never leave through a public API ────────────────────────────


class TestCredentialNeverReturned:
    def test_create_credential_response_has_no_secret(self, monkeypatch):
        added = []

        async def _add(_self, row):
            row.id = uuid.uuid4()
            row.rotated_at = row.created_at = NOW
            added.append(row)

        monkeypatch.setattr(ToolRepository, "add", _add)
        monkeypatch.setattr(tool_service.RegistryAuditRepository, "record", AsyncMock())
        r = _client().post(
            "/tool-credentials",
            json={"kind": "api_key_header", "header_name": "X-Api-Key", "secret": SECRET},
            headers=_headers(),
        )
        assert r.status_code == 201
        _no_secret(r.json())
        stored = added[0].secret_enc
        assert stored.startswith("enc:v1:")
        assert SECRET not in stored
        assert crypto.decrypt(stored, crypto.TOOL_CREDENTIAL_CONTEXT) == SECRET

    def test_server_detail_and_list_have_no_secret(self, monkeypatch):
        server = _server(credential_id=uuid.uuid4())
        monkeypatch.setattr(ToolRepository, "get_server", AsyncMock(return_value=server))
        monkeypatch.setattr(ToolRepository, "list_servers_with_counts", AsyncMock(return_value=[(server, 0, 0)]))
        monkeypatch.setattr(ToolRepository, "list_tools", AsyncMock(return_value=[]))
        client = _client()
        for path in (f"/tool-servers/{server.id}", "/tool-servers"):
            r = client.get(path, headers=_headers())
            assert r.status_code == 200
            _no_secret(r.json())

    def test_create_server_sends_credential_to_gateway_but_not_back(self, monkeypatch):
        cred = SimpleNamespace(
            id=uuid.uuid4(), tenant_id=TENANT_A, kind="bearer", header_name=None,
            secret_enc=crypto.encrypt(SECRET, crypto.TOOL_CREDENTIAL_CONTEXT),
        )
        monkeypatch.setattr(ToolRepository, "get_server_by_name", AsyncMock(return_value=None))
        monkeypatch.setattr(ToolRepository, "get_credential", AsyncMock(return_value=cred))
        rows = []

        async def _add(_self, row):
            if getattr(row, "id", None) is None:
                row.id = uuid.uuid4()
            if hasattr(row, "endpoint_url"):
                row.created_at = row.updated_at = NOW
            rows.append(row)

        monkeypatch.setattr(ToolRepository, "add", _add)
        monkeypatch.setattr(
            ToolRepository, "list_tools",
            AsyncMock(side_effect=lambda _sid: [r for r in rows if type(r).__name__ == "Tool"]),
        )
        monkeypatch.setattr(tool_service.RegistryAuditRepository, "record", AsyncMock())
        discover = AsyncMock(return_value=DiscoverResult(
            protocol_version="2025-11-25",
            tools=[DiscoveredTool(upstream_name="get_usage", description="d", input_schema={"type": "object"})],
        ))
        monkeypatch.setattr(tool_service.tool_gateway_client, "discover", discover)
        r = _client().post(
            "/tool-servers",
            json={"name": "in.acme.crm", "source_type": "mcp_remote", "endpoint_url": "https://crm.example",
                  "credential_id": str(cred.id)},
            headers=_headers(),
        )
        assert r.status_code == 201, r.text
        assert discover.await_args.kwargs["credential"] == {"kind": "bearer", "header_name": None, "secret": SECRET}
        _no_secret(r.json())
        assert [t["name"] for t in r.json()["data"]["tools"]] == ["get_usage"]
        versions = [row for row in rows if type(row).__name__ == "ToolVersion"]
        assert len(versions) == 1
        assert versions[0].status == "draft"
        assert versions[0].version == 1

    def test_other_tenants_credential_cannot_be_attached(self, monkeypatch):
        cred = SimpleNamespace(id=uuid.uuid4(), tenant_id=TENANT_B)
        monkeypatch.setattr(ToolRepository, "get_server_by_name", AsyncMock(return_value=None))
        monkeypatch.setattr(ToolRepository, "get_credential", AsyncMock(return_value=cred))
        r = _client().post(
            "/tool-servers",
            json={"name": "in.acme.crm", "source_type": "mcp_remote", "endpoint_url": "https://crm.example",
                  "credential_id": str(cred.id)},
            headers=_headers(),
        )
        assert r.status_code == 404


class TestToolCapability:
    def test_admin_only(self):
        r = _client().patch(
            "/models/abc/tool-capability",
            json={"supports_tools": True, "supports_parallel_tool_calls": False},
            headers=_headers(roles="[5]"),
        )
        assert r.status_code == 403

    def test_unknown_model_is_404(self, monkeypatch):
        monkeypatch.setattr(ToolRepository, "set_model_tool_capability", AsyncMock(return_value=0))
        r = _client().patch(
            "/models/abc/tool-capability",
            json={"supports_tools": True, "supports_parallel_tool_calls": False},
            headers=_headers(roles="[1]"),
        )
        assert r.status_code == 404

    def test_updates_the_model_row_and_drops_its_cache(self, monkeypatch):
        monkeypatch.setattr(ToolRepository, "set_model_tool_capability", AsyncMock(return_value=1))
        _CACHE.invalidate_all_versions.reset_mock()
        r = _client().patch(
            "/models/abc/tool-capability",
            json={"supports_tools": True, "supports_parallel_tool_calls": True, "tool_call_parser": "gemma4"},
            headers=_headers(roles="[1]"),
        )
        assert r.status_code == 200
        assert r.json()["data"] == {
            "model_id": "abc", "supports_tools": True, "supports_parallel_tool_calls": True,
            "tool_call_parser": "gemma4",
        }
        _CACHE.invalidate_all_versions.assert_awaited_once_with("abc")

    def test_unknown_model_keeps_cache(self, monkeypatch):
        monkeypatch.setattr(ToolRepository, "set_model_tool_capability", AsyncMock(return_value=0))
        _CACHE.invalidate_all_versions.reset_mock()
        r = _client().patch(
            "/models/abc/tool-capability",
            json={"supports_tools": False, "supports_parallel_tool_calls": False},
            headers=_headers(roles="[1]"),
        )
        assert r.status_code == 404
        _CACHE.invalidate_all_versions.assert_not_awaited()


class TestAgentStatusRevocation:
    def _patch(self, monkeypatch, agent, revoke):
        from app.repositories.agent_registry.audit_repository import RegistryAuditRepository

        monkeypatch.setattr(AgentRepository, "get_agent", AsyncMock(return_value=agent))

        async def _set(self, a, status, actor):
            a.status = status

        monkeypatch.setattr(AgentRepository, "set_agent_status", _set)
        monkeypatch.setattr(RegistryAuditRepository, "record", AsyncMock())
        monkeypatch.setattr(agent_service, "set_agent_revoked", revoke)

    @pytest.mark.parametrize("new_status,revoked", [("suspended", True), ("retired", True)])
    def test_block_revokes_agent_tokens(self, monkeypatch, new_status, revoked):
        agent, revoke = _agent(), AsyncMock()
        self._patch(monkeypatch, agent, revoke)
        r = _client().patch(f"/agents/{agent.id}", json={"status": new_status}, headers=_headers())
        assert r.status_code == 200, r.text
        assert revoke.await_args.args[1] == agent.id
        assert revoke.await_args.kwargs == {"revoked": revoked}

    def test_reactivation_lifts_revocation(self, monkeypatch):
        agent, revoke = _agent(status="suspended"), AsyncMock()
        self._patch(monkeypatch, agent, revoke)
        r = _client().patch(f"/agents/{agent.id}", json={"status": "active"}, headers=_headers())
        assert r.status_code == 200, r.text
        assert revoke.await_args.kwargs == {"revoked": False}

    def test_auth_failure_does_not_commit(self, monkeypatch):
        agent = _agent()
        revoke = AsyncMock(side_effect=AppError("Auth service is unavailable.", code="AUTH_SERVICE_UNAVAILABLE", status_code=503))
        self._patch(monkeypatch, agent, revoke)
        session = _session()
        r = _client(session).patch(f"/agents/{agent.id}", json={"status": "suspended"}, headers=_headers())
        assert r.status_code == 503
        session.commit.assert_not_awaited()

    @pytest.mark.parametrize("status,revoked", [("active", False), ("suspended", True)])
    def test_unchanged_status_reapplies_revoke_state(self, monkeypatch, status, revoked):
        # Repairs a marker left out of step by an earlier PATCH whose commit failed.
        agent, revoke = _agent(status=status), AsyncMock()
        self._patch(monkeypatch, agent, revoke)
        r = _client().patch(f"/agents/{agent.id}", json={"status": status}, headers=_headers())
        assert r.status_code == 200
        assert revoke.await_args.kwargs == {"revoked": revoked}


# ── list enrichment and the bindable tool-version list ──────────────────────


class TestLists:
    def test_tool_server_list_carries_tool_counts(self, monkeypatch):
        server = _server()
        monkeypatch.setattr(ToolRepository, "list_servers_with_counts", AsyncMock(return_value=[(server, 3, 1)]))
        r = _client().get("/tool-servers", headers=_headers())
        assert r.status_code == 200
        item = r.json()["data"]["items"][0]
        assert item["id"] == str(server.id)
        assert item["tool_count"] == 3
        assert item["blocked_count"] == 1

    def test_agent_list_carries_latest_published_version(self, monkeypatch):
        published, draft_only = _agent(), _agent()
        page = [(published.id, published.name), (draft_only.id, draft_only.name)]
        monkeypatch.setattr(AgentRepository, "page_agent_ids", AsyncMock(return_value=(page, False)))
        rows = AsyncMock(return_value=[(draft_only, None, None), (published, 4, "svc-llm")])
        monkeypatch.setattr(AgentRepository, "agents_with_latest_published", rows)
        r = _client().get("/agents", headers=_headers())
        assert r.status_code == 200
        items = r.json()["data"]["items"]
        # The page's order, whatever order the detail query returns rows in.
        assert [i["id"] for i in items] == [str(published.id), str(draft_only.id)]
        assert (items[0]["latest_published_version"], items[0]["model_service_id"]) == (4, "svc-llm")
        assert (items[1]["latest_published_version"], items[1]["model_service_id"]) == (None, None)
        assert all(i["owned"] and i["visibility"] == "private" for i in items)
        assert rows.await_args.args[0] == [published.id, draft_only.id]

    def test_bindable_versions_shape_and_filter(self, monkeypatch):
        server = _server(tenant=None, name="in.platform.search")
        tool = _tool(server, name="search")
        tv = _tool_version(tool, version=2)
        monkeypatch.setattr(ToolRepository, "page_tool_ids", AsyncMock(return_value=([(tool.id, tool.name)], False)))
        rows = AsyncMock(return_value=[(tv, tool, server)])
        monkeypatch.setattr(ToolRepository, "versions_with_tools", rows)
        r = _client().get("/tool-versions?status=published", headers=_headers())
        assert r.status_code == 200
        assert rows.await_args.args == ([tool.id], "published")
        assert rows.await_args.kwargs == {"viewer_tenant_id": TENANT_A}
        assert r.json()["data"] == {"items": [{
            "id": str(tv.id), "tool_id": str(tool.id), "tool_name": "search", "tool_status": "active",
            "tool_server_id": str(server.id), "tool_server_name": "in.platform.search", "tenant_id": None,
            "visibility": "private", "owned": False,
            "version": 2, "status": "published", "upstream_name": "search", "side_effect": "read",
            "description": "Usage",
            "input_schema": tv.input_schema,
        }], "next_cursor": None}

    def test_bindable_versions_without_filter(self, monkeypatch):
        monkeypatch.setattr(ToolRepository, "page_tool_ids", AsyncMock(return_value=([], False)))
        rows = AsyncMock(return_value=[])
        monkeypatch.setattr(ToolRepository, "versions_with_tools", rows)
        assert _client().get("/tool-versions", headers=_headers()).status_code == 200
        assert rows.await_args.args == ([], None)

    def test_bindable_versions_rejects_unknown_status(self):
        assert _client().get("/tool-versions?status=active", headers=_headers()).status_code == 422

    def test_bindable_versions_needs_tenant_or_admin(self):
        assert _client().get("/tool-versions", headers=_headers(tenant=None, roles="[2]")).status_code == 403


# ── version lifecycle: published → deprecated → retired ─────────────────────


class TestVersionLifecycle:
    def _audit(self, monkeypatch, module):
        record = AsyncMock()
        monkeypatch.setattr(module.RegistryAuditRepository, "record", record)
        return record

    def _tool_setup(self, monkeypatch, status, tenant=TENANT_A):
        tool = _tool(_server(tenant=tenant))
        tv = _tool_version(tool, status=status)
        tv.updated_by = None
        monkeypatch.setattr(ToolRepository, "get_tool", AsyncMock(return_value=tool))
        monkeypatch.setattr(ToolRepository, "get_version", AsyncMock(return_value=tv))
        return tool, tv

    def _agent_setup(self, monkeypatch, status, tenant=TENANT_A):
        agent = _agent(tenant=tenant)
        av = _agent_version(agent, status=status, spec_hash="a" * 64)
        av.updated_by = None
        monkeypatch.setattr(AgentRepository, "get_agent", AsyncMock(return_value=agent))
        monkeypatch.setattr(AgentRepository, "get_version", AsyncMock(return_value=av))
        monkeypatch.setattr(AgentRepository, "get_bindings", AsyncMock(return_value=[]))
        return agent, av

    @pytest.mark.parametrize("action, before, after", [("deprecate", "published", "deprecated"), ("retire", "deprecated", "retired")])
    def test_tool_version_steps(self, monkeypatch, action, before, after):
        tool, tv = self._tool_setup(monkeypatch, before)
        record = self._audit(monkeypatch, tool_service)
        session = _session()
        r = _client(session).post(f"/tools/{tool.id}/versions/1/{action}", headers=_headers())
        assert r.status_code == 200, r.text
        assert r.json()["data"]["status"] == after
        assert tv.status == after
        kw = record.await_args.kwargs
        assert (kw["entity_type"], kw["entity_id"], kw["action"]) == ("tool_version", tv.id, action)
        assert kw["before"] == {"status": before}
        session.commit.assert_awaited_once()

    @pytest.mark.parametrize("action, before, after", [("deprecate", "published", "deprecated"), ("retire", "deprecated", "retired")])
    def test_agent_version_steps(self, monkeypatch, action, before, after):
        agent, av = self._agent_setup(monkeypatch, before)
        record = self._audit(monkeypatch, agent_service)
        r = _client().post(f"/agents/{agent.id}/versions/1/{action}", headers=_headers())
        assert r.status_code == 200, r.text
        assert r.json()["data"]["status"] == after
        assert av.status == after
        kw = record.await_args.kwargs
        assert (kw["entity_type"], kw["entity_id"], kw["action"]) == ("agent_version", av.id, action)

    @pytest.mark.parametrize(
        "action, status",
        [("deprecate", "draft"), ("deprecate", "deprecated"), ("deprecate", "retired"),
         ("retire", "draft"), ("retire", "published"), ("retire", "retired")],
    )
    def test_other_steps_are_409(self, monkeypatch, action, status):
        tool, tv = self._tool_setup(monkeypatch, status)
        agent, av = self._agent_setup(monkeypatch, status)
        self._audit(monkeypatch, tool_service)
        self._audit(monkeypatch, agent_service)
        session = _session()
        client = _client(session)
        for path in (f"/tools/{tool.id}/versions/1/{action}", f"/agents/{agent.id}/versions/1/{action}"):
            r = client.post(path, headers=_headers())
            assert r.status_code == 409, path
            assert r.json()["detail"]["code"] == "INVALID_STATUS_TRANSITION", path
        assert tv.status == status
        assert av.status == status
        session.commit.assert_not_awaited()

    def test_other_tenants_versions_are_404(self, monkeypatch):
        tool, _ = self._tool_setup(monkeypatch, "published", tenant=TENANT_B)
        agent, _ = self._agent_setup(monkeypatch, "published", tenant=TENANT_B)
        client = _client()
        assert client.post(f"/tools/{tool.id}/versions/1/deprecate", headers=_headers()).status_code == 404
        assert client.post(f"/agents/{agent.id}/versions/1/deprecate", headers=_headers()).status_code == 404

    def test_tenant_admin_cannot_step_global_tool_version(self, monkeypatch):
        tool, tv = self._tool_setup(monkeypatch, "published", tenant=None)
        r = _client().post(f"/tools/{tool.id}/versions/1/deprecate", headers=_headers())
        assert r.status_code == 403
        assert tv.status == "published"

    def test_readers_cannot_step(self, monkeypatch):
        tool, _ = self._tool_setup(monkeypatch, "published")
        agent, _ = self._agent_setup(monkeypatch, "published")
        client = _client()
        for path in (f"/tools/{tool.id}/versions/1/deprecate", f"/agents/{agent.id}/versions/1/retire"):
            assert client.post(path, headers=_headers(roles="[2]")).status_code == 403

    def test_missing_version_is_404(self, monkeypatch):
        tool, _ = self._tool_setup(monkeypatch, "published")
        monkeypatch.setattr(ToolRepository, "get_version", AsyncMock(return_value=None))
        assert _client().post(f"/tools/{tool.id}/versions/9/retire", headers=_headers()).status_code == 404


class TestStructuredPublishErrors:
    @pytest.mark.asyncio
    async def test_errors_are_code_message_field(self, monkeypatch):
        agent = _agent()
        av = _agent_version(agent)
        tool = _tool(_server())
        tv = _tool_version(tool, status="draft", side_effect="write")
        monkeypatch.setattr(AgentRepository, "get_agent", AsyncMock(return_value=agent))
        monkeypatch.setattr(AgentRepository, "get_version", AsyncMock(return_value=av))
        monkeypatch.setattr(AgentRepository, "get_bindings", AsyncMock(return_value=[_binding(av, tv)]))
        monkeypatch.setattr(AgentRepository, "tool_versions_with_tools", AsyncMock(return_value={tv.id: (tv, tool)}))
        monkeypatch.setattr(AgentRepository, "model_service_capability", AsyncMock(return_value=None))
        session = _session()
        scope = CallerScope(TENANT_A, False, True, "u")
        with pytest.raises(ValidationError) as exc:
            await agent_service.publish_agent_version(session, scope, agent.id, 1)
        assert exc.value.code == "MODEL_SERVICE_NOT_FOUND"
        assert exc.value.errors == [
            {"code": "MODEL_SERVICE_NOT_FOUND", "message": "Model service 'svc-llm' not found.", "field": "model_service_id"},
            {"code": "TOOL_VERSION_NOT_PUBLISHED",
             "message": "Tool version bound as 'get_usage' is draft, not published.", "field": "bindings.get_usage"},
            {"code": "WRITE_TOOL_APPROVAL_REQUIRED",
             "message": "'get_usage' is a write tool; its binding must set approval_mode 'never'.",
             "field": "bindings.get_usage"},
        ]
