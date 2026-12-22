"""Tool and agent registry: the pure rules — definition/spec hashes, drift
planning, publish validation, the agent spec schema, caller scope
(cross-tenant 404, global = ADMIN only) and credential encryption context."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import uuid
from types import SimpleNamespace

import pytest
from pydantic import ValidationError as PydanticValidationError

from app.core import service_credentials_crypto as crypto
from app.core.exceptions import AppError, EntityNotFoundError, InsufficientPermissionsError, ValidationError
from app.schemas.agent_registry.agent import AgentCreate, AgentSpec
from app.schemas.agent_registry.tool import (
    DiscoveredTool,
    ToolCapabilityUpdate,
    ToolCredentialCreate,
    ToolCredentialItem,
    ToolServerCreate,
    ToolVersionItem,
)
from app.services.agent_registry import tool_service
from app.services.agent_registry.drift import StoredTool, index_discovered, plan_refresh, tool_name
from app.services.agent_registry.hashing import binding_row, definition_hash, spec_hash
from app.services.agent_registry.publish_validation import BoundTool, ModelServiceInfo, validate_agent_publish
from app.services.agent_registry.scope import (
    CallerScope,
    caller_scope,
    ensure_visible,
    ensure_writable,
    owning_tenant,
    require_read,
)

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


def _tool(name="get_usage", description="Usage", schema=None, side_effect="read"):
    return DiscoveredTool(
        upstream_name=name,
        description=description,
        input_schema=schema or {"type": "object", "properties": {"month": {"type": "string"}}},
        side_effect=side_effect,
    )


# ── hashes ──────────────────────────────────────────────────────────────────


class TestHashes:
    def test_definition_hash_is_sha256_of_canonical_json(self):
        d = _tool().definition()
        expected = hashlib.sha256(
            json.dumps(
                {k: d[k] for k in ("upstream_name", "description", "input_schema", "output_schema", "http_binding", "side_effect")},
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        assert definition_hash(d) == expected
        assert len(expected) == 64

    def test_definition_hash_ignores_key_order(self):
        a = _tool(schema={"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": "integer"}}})
        b = _tool(schema={"properties": {"b": {"type": "integer"}, "a": {"type": "string"}}, "type": "object"})
        assert definition_hash(a.definition()) == definition_hash(b.definition())

    def test_definition_hash_changes_with_side_effect(self):
        assert definition_hash(_tool(side_effect="read").definition()) != definition_hash(
            _tool(side_effect="write").definition()
        )

    def test_definition_hash_changes_with_description(self):
        assert definition_hash(_tool().definition()) != definition_hash(_tool(description="Other").definition())

    def test_spec_hash_independent_of_binding_order(self):
        tv1, tv2 = uuid.uuid4(), uuid.uuid4()
        rows = [binding_row("b", tv2, "never", None), binding_row("a", tv1, None, {"x": 1})]
        assert spec_hash(SPEC, "svc", rows) == spec_hash(SPEC, "svc", list(reversed(rows)))

    def test_spec_hash_covers_model_service_and_bindings(self):
        rows = [binding_row("a", uuid.uuid4(), None, None)]
        base = spec_hash(SPEC, "svc", rows)
        assert base != spec_hash(SPEC, "svc-2", rows)
        assert base != spec_hash(SPEC, "svc", [])


# ── drift ───────────────────────────────────────────────────────────────────


def _stored(name="get_usage", status="active", latest=1, latest_hash="h1", published_hash="h1"):
    return StoredTool(uuid.uuid4(), name, status, latest, latest_hash, published_hash)


class TestDrift:
    def test_tool_name_is_sanitised_and_capped(self):
        assert tool_name("crm.contacts/search") == "crm_contacts_search"
        assert len(tool_name("x" * 200)) == 64

    def test_new_tool_is_planned(self):
        plan = plan_refresh([], index_discovered([_tool()]))
        assert [d.name for d in plan.new_tools] == ["get_usage"]
        assert plan.blocks == []
        assert plan.new_versions == []

    def test_unchanged_definition_does_nothing(self):
        d = index_discovered([_tool()])
        h = d["get_usage"].definition_hash
        plan = plan_refresh([_stored(latest_hash=h, published_hash=h)], d)
        assert (plan.new_tools, plan.new_versions, plan.blocks) == ([], [], [])

    def test_changed_definition_of_published_tool_drafts_and_blocks(self):
        d = index_discovered([_tool(description="changed")])
        s = _stored(latest=3, latest_hash="old", published_hash="old")
        plan = plan_refresh([s], d)
        assert [(v[0].tool_id, v[1]) for v in plan.new_versions] == [(s.tool_id, 4)]
        assert plan.blocks == [(s, "definition_changed")]

    def test_changed_definition_without_published_version_only_drafts(self):
        d = index_discovered([_tool(description="changed")])
        plan = plan_refresh([_stored(latest_hash="old", published_hash=None)], d)
        assert len(plan.new_versions) == 1
        assert plan.blocks == []

    def test_existing_draft_matching_upstream_is_not_duplicated_but_still_blocked(self):
        d = index_discovered([_tool(description="changed")])
        h = d["get_usage"].definition_hash
        s = _stored(latest=2, latest_hash=h, published_hash="old")
        plan = plan_refresh([s], d)
        assert plan.new_versions == []
        assert plan.blocks == [(s, "definition_changed")]

    def test_already_blocked_tool_is_not_blocked_again(self):
        d = index_discovered([_tool(description="changed")])
        plan = plan_refresh([_stored(status="blocked", latest_hash="x", published_hash="old")], d)
        assert plan.blocks == []
        assert len(plan.new_versions) == 1

    def test_removed_upstream_blocks(self):
        s = _stored(name="gone")
        plan = plan_refresh([s], index_discovered([]))
        assert plan.blocks == [(s, "removed_upstream")]

    def test_retired_tool_is_ignored(self):
        d = index_discovered([_tool(description="changed")])
        plan = plan_refresh([_stored(status="retired", latest_hash="old")], d)
        assert (plan.new_versions, plan.blocks) == ([], [])

    def test_name_collision_is_rejected(self):
        tools = [_tool(name="a.b"), _tool(name="a/b")]
        with pytest.raises(AppError) as exc:
            index_discovered(tools)
        assert exc.value.code == "TOOL_NAME_COLLISION"


class TestDiscoveredToolSchema:
    def test_input_schema_root_must_be_object(self):
        with pytest.raises(PydanticValidationError):
            _tool(schema={"type": "string"})

    def test_description_over_4kb_rejected(self):
        with pytest.raises(PydanticValidationError):
            _tool(description="é" * 2049)

    def test_side_effect_defaults_to_write(self):
        assert DiscoveredTool(upstream_name="x", input_schema={"type": "object"}).side_effect == "write"


# ── publish validation ──────────────────────────────────────────────────────

_CAPABLE = ModelServiceInfo(is_published=True, supports_tools=True, supports_parallel_tool_calls=False)


def _bound(**kw):
    base = dict(
        exposed_name="get_usage",
        tool_version_id=uuid.uuid4(),
        approval_mode=None,
        found=True,
        tool_tenant_id=7,
        version_status="published",
        tool_status="active",
        side_effect="read",
    )
    base.update(kw)
    return BoundTool(**base)


def _codes(service=_CAPABLE, spec=SPEC, bindings=None, tenant=7):
    return [
        p.code
        for p in validate_agent_publish(
            agent_tenant_id=tenant,
            model_service_id="svc",
            service=service,
            spec=spec,
            bindings=[_bound()] if bindings is None else bindings,
        )
    ]


class TestPublishValidation:
    def test_valid_publish_has_no_problems(self):
        assert _codes() == []

    def test_global_tool_is_allowed(self):
        assert _codes(bindings=[_bound(tool_tenant_id=None)]) == []

    @pytest.mark.parametrize(
        "service, code",
        [
            (None, "MODEL_SERVICE_NOT_FOUND"),
            (ModelServiceInfo(False, True, True), "MODEL_SERVICE_NOT_PUBLISHED"),
            (ModelServiceInfo(True, False, False), "MODEL_NOT_TOOL_CAPABLE"),
        ],
    )
    def test_model_service_checks(self, service, code):
        assert code in _codes(service=service)

    def test_unpublished_tool_version(self):
        assert _codes(bindings=[_bound(version_status="draft")]) == ["TOOL_VERSION_NOT_PUBLISHED"]

    def test_blocked_tool(self):
        assert _codes(bindings=[_bound(tool_status="blocked")]) == ["TOOL_BLOCKED"]

    def test_other_tenants_tool_reads_as_not_found(self):
        assert _codes(bindings=[_bound(tool_tenant_id=8)]) == ["TOOL_VERSION_NOT_FOUND"]

    def test_missing_tool_version(self):
        assert _codes(bindings=[_bound(found=False)]) == ["TOOL_VERSION_NOT_FOUND"]

    def test_duplicate_exposed_name(self):
        assert _codes(bindings=[_bound(), _bound()]) == ["DUPLICATE_EXPOSED_NAME"]

    def test_write_tool_needs_explicit_never(self):
        assert _codes(bindings=[_bound(side_effect="write")]) == ["WRITE_TOOL_APPROVAL_REQUIRED"]
        assert _codes(bindings=[_bound(side_effect="write", approval_mode="never")]) == []

    def test_limits_above_platform_maxima(self):
        spec = json.loads(json.dumps(SPEC))
        spec["limits"]["max_steps"] = 51
        spec["limits"]["max_wall_clock_s"] = 601
        assert _codes(spec=spec) == ["LIMIT_ABOVE_PLATFORM_MAX", "LIMIT_ABOVE_PLATFORM_MAX"]

    def test_invalid_spec(self):
        assert _codes(spec={**SPEC, "graph": "supervisor"}) == ["INVALID_AGENT_SPEC"]

    def test_parallel_tool_calls_needs_model_support(self):
        spec = json.loads(json.dumps(SPEC))
        spec["llm"]["parallel_tool_calls"] = True
        assert _codes(spec=spec) == ["MODEL_NOT_PARALLEL_TOOL_CAPABLE"]
        assert _codes(spec=spec, service=ModelServiceInfo(True, True, True)) == []

    def test_all_failures_reported_together(self):
        codes = _codes(service=None, bindings=[_bound(version_status="draft", side_effect="write")])
        assert codes == ["MODEL_SERVICE_NOT_FOUND", "TOOL_VERSION_NOT_PUBLISHED", "WRITE_TOOL_APPROVAL_REQUIRED"]


# ── request schemas ─────────────────────────────────────────────────────────


class TestSchemas:
    def test_agent_spec_rejects_unknown_fields(self):
        with pytest.raises(PydanticValidationError):
            AgentSpec.model_validate({**SPEC, "extra": 1})

    def test_instructions_capped_at_32kb(self):
        with pytest.raises(PydanticValidationError):
            AgentSpec.model_validate({**SPEC, "instructions": "x" * (32 * 1024 + 1)})

    def test_approval_mode_other_than_never_rejected(self):
        body = {
            "name": "usage-helper",
            "model_service_id": "svc",
            "spec": SPEC,
            "bindings": [{"tool_version_id": str(uuid.uuid4()), "exposed_name": "a", "approval_mode": "always"}],
        }
        with pytest.raises(PydanticValidationError):
            AgentCreate.model_validate(body)

    def test_duplicate_exposed_name_rejected_on_write(self):
        tv = str(uuid.uuid4())
        body = {
            "name": "usage-helper",
            "model_service_id": "svc",
            "spec": SPEC,
            "bindings": [{"tool_version_id": tv, "exposed_name": "a"}, {"tool_version_id": tv, "exposed_name": "a"}],
        }
        with pytest.raises(PydanticValidationError, match="unique"):
            AgentCreate.model_validate(body)

    @pytest.mark.parametrize("name", ["acme", "In.Acme.crm", "in..acme"])
    def test_server_name_must_be_reverse_dns(self, name):
        with pytest.raises(PydanticValidationError):
            ToolServerCreate(name=name, source_type="mcp_remote", endpoint_url="https://x.example")

    @pytest.mark.parametrize("url", ["ftp://x.example", "file:///etc/passwd", "x.example", "https://"])
    def test_server_endpoint_must_be_http_url(self, url):
        with pytest.raises(PydanticValidationError):
            ToolServerCreate(name="in.acme.crm", source_type="mcp_remote", endpoint_url=url)

    @pytest.mark.parametrize(
        "url, shown",
        [
            ("https://user:pass@crm.example/mcp", "https://crm.example/mcp"),
            ("https://crm.example/mcp?api_key=k&v=2#top", "https://crm.example/mcp"),
            ("https://u:p@crm.example:8443/mcp?token=t", "https://crm.example:8443/mcp"),
            ("http://[::1]:9000/mcp?key=k", "http://[::1]:9000/mcp"),
            ("https://crm.example", "https://crm.example"),
        ],
    )
    def test_another_tenant_sees_the_server_url_without_userinfo_or_query(self, url, shown):
        assert tool_service._shown_endpoint_url(url, owned=False) == shown
        assert tool_service._shown_endpoint_url(url, owned=True) == url

    def test_another_tenant_sees_an_openapi_base_url_without_its_key(self):
        item = ToolVersionItem(
            id=uuid.uuid4(), tool_id=uuid.uuid4(), version=1, upstream_name="getUsage", description="d",
            input_schema={"type": "object"}, side_effect="read", definition_hash="h", timeout_ms=1000, max_output_bytes=65536,
            status="published", created_at="2026-12-22T00:00:00Z",
            http_binding={"method": "GET", "base_url": "https://u:p@api.example/v1?key=k", "path": "/usage"},
        )
        shown = tool_service._shown_version(item, owned=False)
        assert shown.http_binding == {"method": "GET", "base_url": "https://api.example/v1", "path": "/usage"}
        assert item.http_binding["base_url"] == "https://u:p@api.example/v1?key=k"
        assert tool_service._shown_version(item, owned=True) is item

    def test_openapi_needs_doc(self):
        with pytest.raises(PydanticValidationError):
            ToolServerCreate(name="in.acme.crm", source_type="openapi", endpoint_url="https://x.example")

    def test_global_flag_alias(self):
        body = ToolServerCreate.model_validate(
            {"name": "in.acme.crm", "source_type": "mcp_remote", "endpoint_url": "https://x.example", "global": True}
        )
        assert body.is_global is True

    def test_api_key_header_needs_header_name(self):
        with pytest.raises(PydanticValidationError):
            ToolCredentialCreate(kind="api_key_header", secret="s")

    def test_parallel_capability_needs_tools(self):
        with pytest.raises(PydanticValidationError):
            ToolCapabilityUpdate(supports_tools=False, supports_parallel_tool_calls=True)

    def test_credential_item_has_no_secret_field(self):
        assert "secret" not in ToolCredentialItem.model_fields
        assert "secret_enc" not in ToolCredentialItem.model_fields


# ── scope ───────────────────────────────────────────────────────────────────


def _request(headers):
    return SimpleNamespace(headers=headers)


class TestScope:
    def test_parses_headers(self):
        s = caller_scope(_request({"X-Tenant-ID": "7", "X-Permission-IDS": "[5]", "X-User-ID": "u"}))
        assert s == CallerScope(tenant_id=7, is_admin=False, can_write=True, user_id="u")

    def test_non_integer_tenant_rejected(self):
        request = _request({"X-Tenant-ID": "acme"})
        with pytest.raises(ValidationError):
            caller_scope(request)

    def test_read_needs_tenant_or_admin(self):
        scope = CallerScope(None, False, False, None)
        with pytest.raises(InsufficientPermissionsError):
            require_read(scope)
        require_read(CallerScope(None, True, True, None))

    def test_other_tenant_row_is_404(self):
        scope = CallerScope(7, False, True, None)
        with pytest.raises(EntityNotFoundError):
            ensure_visible(scope, 8, "Tool server")

    def test_admin_of_other_tenant_also_gets_404(self):
        scope = CallerScope(7, True, True, None)
        with pytest.raises(EntityNotFoundError):
            ensure_visible(scope, 8, "Tool server")

    def test_global_row_visible_but_admin_only_to_write(self):
        tenant_admin = CallerScope(7, False, True, None)
        ensure_visible(tenant_admin, None, "Tool server")
        with pytest.raises(InsufficientPermissionsError):
            ensure_writable(tenant_admin, None, "Tool server")
        ensure_writable(CallerScope(7, True, True, None), None, "Tool server")

    def test_global_create_is_admin_only(self):
        scope = CallerScope(7, False, True, None)
        with pytest.raises(InsufficientPermissionsError):
            owning_tenant(scope, True)
        assert owning_tenant(CallerScope(None, True, True, None), True) is None

    def test_tenant_create_needs_tenant(self):
        scope = CallerScope(None, True, True, None)
        with pytest.raises(ValidationError):
            owning_tenant(scope, False)


# ── credential encryption context ───────────────────────────────────────────


class TestCredentialContext:
    @pytest.fixture(autouse=True)
    def _key(self):
        crypto.configure_key(base64.b64encode(os.urandom(32)).decode())
        yield
        crypto.configure_key(None)

    def test_tool_credential_round_trip(self):
        token = crypto.encrypt("s3cret", crypto.TOOL_CREDENTIAL_CONTEXT)
        assert crypto.decrypt(token, crypto.TOOL_CREDENTIAL_CONTEXT) == "s3cret"

    def test_contexts_do_not_cross_decrypt(self):
        tool_token = crypto.encrypt("s3cret", crypto.TOOL_CREDENTIAL_CONTEXT)
        assert crypto.decrypt(tool_token) is None
        llm_token = crypto.encrypt("sk-llm")
        assert crypto.decrypt(llm_token, crypto.TOOL_CREDENTIAL_CONTEXT) is None

    def test_default_context_is_unchanged_llm_auth_token(self):
        """Ciphertext written before the context parameter existed (AAD
        b"llm_auth_token") still decrypts with the default call."""
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        key = base64.b64decode(crypto._configured_key)
        nonce = os.urandom(12)
        raw = AESGCM(key).encrypt(nonce, b"sk-legacy", b"llm_auth_token")
        token = "enc:v1:" + base64.urlsafe_b64encode(nonce + raw).decode()
        assert crypto.decrypt(token) == "sk-legacy"
