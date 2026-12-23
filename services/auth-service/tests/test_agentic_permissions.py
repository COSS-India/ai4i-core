"""Gateway permissions for the agentic framework (tool/agent registry, runs).

api_permissions.json ids must match the ids b3c9e2f7a1d4 seeds, every
registry/runs route must be mapped (an unmapped route is public at the
gateway), and run tokens keep their own allowlist.
"""
import importlib.util
import json
import re
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import Response

from app.core.jwt_verifier import AuthClaims
from app.core.permission_checker import (
    PermissionChecker,
    get_global_endpoint_permission_map,
    set_global_endpoint_permission_map,
)
from app.routes.validation import _validate_jwt
from tests.test_run_tokens import (  # noqa: F401  (fixtures)
    _mint,
    _validate,
    api_keys,
    client,
    redis,
    signing_key,
)

_REPO = Path(__file__).resolve().parents[3]
_PERMISSIONS_JSON = Path(__file__).resolve().parents[1] / "api_permissions.json"
_MIGRATION_PATH = (
    _REPO / "infrastructure" / "databases" / "migrations" / "postgres" / "alembic"
    / "versions" / "ai4iplatform_auth" / "b3c9e2f7a1d4_seed_agentic_permissions.py"
)
_ROUTE_FILES = {
    # file: (prefix the router is mounted under)
    _REPO / "services/harness-service/app/registry/routes/tools.py": "/api/v1",
    _REPO / "services/harness-service/app/registry/routes/agents.py": "/api/v1",
    _REPO / "services/harness-service/app/registry/routes/skills.py": "/api/v1",
    _REPO / "services/harness-service/app/registry/routes/limits.py": "/api/v1",
    _REPO / "services/platform-core-service/app/routes/model_tool_capability.py": "/api/v1",
    _REPO / "services/harness-service/app/routes/runs.py": "/api/v1",
    _REPO / "services/harness-service/app/routes/threads.py": "/api/v1",
    _REPO / "services/harness-service/app/a2a/routes.py": "/api/v1",
}

ADMIN_SENTINEL = 1
MODEL_UPDATE = 56

# endpoint → permission name it must require.
EXPECTED = {
    "GET:/api/v1/tool-servers": "tools.read",
    "POST:/api/v1/tool-servers": "tools.write",
    "GET:/api/v1/tool-servers/{server_id}": "tools.read",
    "PATCH:/api/v1/tool-servers/{server_id}": "tools.write",
    "POST:/api/v1/tool-servers/{server_id}/refresh": "tools.write",
    "PUT:/api/v1/tool-servers/{server_id}/credential": "tools.write",
    "DELETE:/api/v1/tool-servers/{server_id}/credential": "tools.write",
    # Sharing decides who may use an item, so it needs the publish permission.
    "PATCH:/api/v1/tool-servers/{server_id}/visibility": "tools.publish",
    "PATCH:/api/v1/tool-servers/{server_id}/share-key": "tools.publish",
    "GET:/api/v1/tools": "tools.read",
    "GET:/api/v1/tools/{tool_id}": "tools.read",
    "POST:/api/v1/tools/{tool_id}/versions": "tools.write",
    "PATCH:/api/v1/tools/{tool_id}/versions/{version}": "tools.write",
    "POST:/api/v1/tools/{tool_id}/versions/{version}/tests": "tools.write",
    "GET:/api/v1/tools/{tool_id}/versions/{version}/tests": "tools.read",
    # The review decides what agents may call: publish permission.
    "POST:/api/v1/tools/{tool_id}/versions/{version}/review": "tools.publish",
    "POST:/api/v1/tools/{tool_id}/versions/{version}/status": "tools.publish",
    # Skills reuse the tool permissions: whoever manages tools manages skills.
    "GET:/api/v1/skills": "tools.read",
    "POST:/api/v1/skills": "tools.write",
    "GET:/api/v1/skills/{skill_id}": "tools.read",
    "GET:/api/v1/skills/{skill_id}/versions/{version}": "tools.read",
    "PUT:/api/v1/skills/{skill_id}": "tools.write",
    "DELETE:/api/v1/skills/{skill_id}": "tools.write",
    "POST:/api/v1/skills/{skill_id}/versions/{version}/publish": "tools.publish",
    "POST:/api/v1/skills/{skill_id}/versions/{version}/deprecate": "tools.publish",
    "PATCH:/api/v1/skills/{skill_id}/visibility": "tools.publish",
    "GET:/api/v1/agents": "agents.read",
    "GET:/api/v1/agents/limits": "agents.read",
    "POST:/api/v1/agents": "agents.write",
    "GET:/api/v1/agents/{agent_id}": "agents.read",
    "PATCH:/api/v1/agents/{agent_id}": "agents.write",
    "POST:/api/v1/agents/{agent_id}/versions": "agents.write",
    "GET:/api/v1/agents/{agent_id}/versions/{version}": "agents.read",
    "PUT:/api/v1/agents/{agent_id}/versions/{version}": "agents.write",
    "POST:/api/v1/agents/{agent_id}/versions/{version}/tests": "agents.write",
    "GET:/api/v1/agents/{agent_id}/versions/{version}/tests": "agents.read",
    "POST:/api/v1/agents/{agent_id}/versions/{version}/review": "agents.publish",
    "POST:/api/v1/agents/{agent_id}/versions/{version}/deprecate": "agents.publish",
    "POST:/api/v1/agents/{agent_id}/versions/{version}/retire": "agents.publish",
    "PATCH:/api/v1/agents/{agent_id}/visibility": "agents.publish",
    "GET:/api/v1/runs": "agents.run",
    "POST:/api/v1/runs": "agents.run",
    "GET:/api/v1/runs/{run_id}": "agents.run",
    "GET:/api/v1/runs/{run_id}/events": "agents.run",
    "POST:/api/v1/runs/{run_id}/cancel": "agents.run",
    "GET:/api/v1/threads/{thread_id}/messages": "agents.run",
    "GET:/api/v1/a2a/{agent_id}/.well-known/agent-card.json": "agents.run",
    "POST:/api/v1/a2a/{agent_id}": "agents.run",
}


def _load_migration():
    spec = importlib.util.spec_from_file_location("_agentic_perm_migration", _MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def migration():
    return _load_migration()


@pytest.fixture(scope="module")
def name_to_id(migration):
    return {name: pid for pid, name, _, _ in migration.PERMISSIONS}


@pytest.fixture(scope="module")
def perm_map():
    return {
        m["endpoint"]: int(m["permissionRequired"])
        for m in json.loads(_PERMISSIONS_JSON.read_text())["apiMappings"]
    }


@pytest.fixture
def real_map(perm_map):
    saved = get_global_endpoint_permission_map()
    set_global_endpoint_permission_map(perm_map)
    yield perm_map
    set_global_endpoint_permission_map(saved)


def _declared_routes(path: Path, mount: str) -> set[str]:
    src = path.read_text()
    prefix = re.search(r'APIRouter\((?:[^)]*?)prefix="([^"]*)"', src)
    prefix = prefix.group(1) if prefix else ""
    found = set()
    for method, route in re.findall(r'@router\.(get|post|put|patch|delete)\(\s*"([^"]*)"', src):
        found.add(f"{method.upper()}:{mount}{prefix}{route}")
    return found


class TestMapping:
    def test_ids_match_migration(self, perm_map, name_to_id):
        for endpoint, name in EXPECTED.items():
            assert perm_map.get(endpoint) == name_to_id[name], endpoint

    def test_tool_capability_needs_model_update(self, perm_map):
        # Not the admin sentinel: USAGE VIEWER holds 1 for its dashboards.
        assert perm_map["PATCH:/api/v1/models/{model_id}/tool-capability"] == MODEL_UPDATE

    def test_every_declared_route_is_mapped(self, perm_map):
        declared = set()
        for path, mount in _ROUTE_FILES.items():
            declared |= _declared_routes(path, mount)
        assert len(declared) == len(EXPECTED) + 1  # + tool-capability
        assert declared - set(perm_map) == set()

    def test_ids_unique_and_unused_elsewhere(self, perm_map, name_to_id):
        ids = list(name_to_id.values())
        assert len(set(ids)) == len(ids)
        ours = set(EXPECTED)
        for endpoint, pid in perm_map.items():
            if pid in ids:
                assert endpoint in ours, f"{endpoint} reuses agentic permission id {pid}"

    @pytest.mark.parametrize(
        "method,path,name",
        [
            ("PUT", "/api/v1/agents/5b0e/versions/3", "agents.write"),
            ("POST", "/api/v1/agents/5b0e/versions/3/review", "agents.publish"),
            ("POST", "/api/v1/agents/5b0e/versions/3/tests", "agents.write"),
            ("GET", "/api/v1/runs/9f1c/events", "agents.run"),
            ("POST", "/api/v1/tools/7/versions/2/review", "tools.publish"),
            ("POST", "/api/v1/tools/7/versions/2/tests", "tools.write"),
            ("GET", "/api/v1/tools/7", "tools.read"),
            ("PUT", "/api/v1/tool-servers/7/credential", "tools.write"),
            ("PATCH", "/api/v1/tool-servers/7/share-key", "tools.publish"),
            ("POST", "/api/v1/agents/5b0e/versions/3/deprecate", "agents.publish"),
            ("GET", "/api/v1/runs", "agents.run"),
            ("GET", "/api/v1/runs/9f1c", "agents.run"),
            ("GET", "/api/v1/tools/7/versions/2/tests", "tools.read"),
            ("GET", "/api/v1/a2a/5b0e/.well-known/agent-card.json", "agents.run"),
            ("POST", "/api/v1/a2a/5b0e", "agents.run"),
            ("GET", "/api/v1/skills", "tools.read"),
            ("PUT", "/api/v1/skills/5b0e", "tools.write"),
            ("DELETE", "/api/v1/skills/5b0e", "tools.write"),
            ("POST", "/api/v1/skills/5b0e/versions/2/publish", "tools.publish"),
        ],
    )
    def test_template_lookup(self, perm_map, name_to_id, method, path, name):
        checker = PermissionChecker()
        checker._api_permission_map = perm_map
        assert checker.get_required_permission(method, path) == name_to_id[name]


class TestGrants:
    def test_role_grants(self, migration):
        every = {p[1] for p in migration.PERMISSIONS}
        read_and_run = {"tools.read", "agents.read", "agents.run"}
        assert {k: set(v) for k, v in migration.GRANTS.items()} == {
            "ADMIN": every,
            "TENANT ADMIN": every,
            "MODERATOR": read_and_run,
            "USER": read_and_run,
        }

    def test_linear_after_head(self, migration):
        assert migration.down_revision == "a6b7c8d9e0f1"


def _claims(permission_ids: list[int]) -> AuthClaims:
    return AuthClaims(
        user_id="11111111-1111-1111-1111-111111111111",
        tenant_id="1",
        permission_ids=permission_ids,
        roles=[],
        token_type="access_token",
        token_id=None,
        raw={"iat": 1000.0, "sub": "u", "type": "access_token"},
    )


def _request(method: str, uri: str) -> MagicMock:
    request = MagicMock()
    request.headers = {"X-Original-Method": method, "X-Original-URI": uri}
    return request


async def _validate_with(permission_ids, method, uri):
    with patch("app.routes.validation.get_jwt_verifier") as verifier, \
         patch("app.routes.validation.check_token_revocation", AsyncMock(return_value=False)):
        verifier.return_value.verify = AsyncMock(return_value=_claims(permission_ids))
        return await _validate_jwt("token", _request(method, uri), Response(), AsyncMock())


@pytest.mark.asyncio
class TestValidateJwt:
    async def test_user_without_agents_write_403(self, real_map, name_to_id):
        user = [name_to_id[n] for n in ("tools.read", "agents.read", "agents.run")]
        result = await _validate_with(user, "POST", "/api/v1/agents")
        assert result.status_code == 403
        assert b"INSUFFICIENT_PERMISSIONS" in result.body

    async def test_tenant_admin_can_create_agent(self, real_map, name_to_id):
        tenant_admin = [5, *name_to_id.values()]
        result = await _validate_with(tenant_admin, "POST", "/api/v1/agents")
        assert result.valid is True

    async def test_user_can_start_run(self, real_map, name_to_id):
        result = await _validate_with([name_to_id["agents.run"]], "POST", "/api/v1/runs")
        assert result.valid is True

    async def test_user_can_list_runs_with_query(self, real_map, name_to_id):
        uri = "/api/v1/runs?agent_id=5b0e&limit=20"
        assert (await _validate_with([name_to_id["agents.run"]], "GET", uri)).valid is True
        assert (await _validate_with([], "GET", uri)).status_code == 403

    async def test_user_cannot_retire_agent_version(self, real_map, name_to_id):
        user = [name_to_id[n] for n in ("tools.read", "agents.read", "agents.run")]
        for uri in (
            "/api/v1/agents/a1/versions/1/retire",
            "/api/v1/tools/t1/versions/1/review",
            "/api/v1/tools/t1/versions/1/status",
        ):
            assert (await _validate_with(user, "POST", uri)).status_code == 403, uri

    async def test_usage_viewer_cannot_set_tool_capability(self, real_map):
        # USAGE VIEWER holds the admin sentinel (1) but not model.update (56).
        result = await _validate_with([ADMIN_SENTINEL], "PATCH", "/api/v1/models/m1/tool-capability")
        assert result.status_code == 403

    async def test_admin_can_set_tool_capability(self, real_map):
        result = await _validate_with([ADMIN_SENTINEL, MODEL_UPDATE], "PATCH", "/api/v1/models/m1/tool-capability")
        assert result.valid is True

    async def test_tenant_admin_cannot_set_tool_capability(self, real_map, name_to_id):
        result = await _validate_with([5, *name_to_id.values()], "PATCH", "/api/v1/models/m1/tool-capability")
        assert result.status_code == 403

    async def test_no_permissions_run_routes_403(self, real_map):
        for uri, method in (("/api/v1/runs", "POST"), ("/api/v1/threads/t1/messages", "GET")):
            result = await _validate_with([], method, uri)
            assert result.status_code == 403, uri


class TestRunTokensUnaffected:
    """Run tokens carry permission_ids [] and are gated by their own
    allowlist; mapping the agentic routes must not open or close anything
    for them."""

    def test_allowlisted_route_still_200(self, client, real_map):
        resp, _ = _mint(client)
        assert _validate(client, resp.json()["token"], ("POST", "/api/v1/chat/completions")).status_code == 200

    @pytest.mark.parametrize(
        "route", [("POST", "/api/v1/runs"), ("POST", "/api/v1/agents"), ("GET", "/api/v1/tool-servers")]
    )
    def test_agentic_routes_closed_to_run_tokens(self, client, real_map, route):
        resp, _ = _mint(client)
        r = _validate(client, resp.json()["token"], route)
        assert r.status_code == 403
        assert r.json()["error"] == "INSUFFICIENT_PERMISSIONS"
