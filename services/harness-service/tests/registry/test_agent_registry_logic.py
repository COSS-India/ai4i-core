"""Tool and agent registry: the pure rules — definition/spec hashes, drift
planning, publish validation, the agent spec schema, caller scope
(cross-tenant 404, global = ADMIN only) and credential encryption context."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError as PydanticValidationError
from starlette.datastructures import Headers

from app.core import crypto
from ai4i_core.exceptions import AppError, EntityNotFoundError, InsufficientPermissionsError, ValidationError
from app.registry.schemas.agent import AgentCreate, AgentSpec
from app.registry.repositories.agent_repository import ModelServiceInfo
from app.registry.schemas.tool import (
    CredentialState,
    DiscoveredTool,
    ToolServerCreate,
    ToolServerDetail,
    server_config,
)
from app.registry.services.drift import index_discovered, plan_refresh, tool_name
from app.registry.services.hashing import binding_row, definition_hash, spec_hash
from app.registry.services.publish_validation import BoundTool, validate_agent_publish
from app.registry.services.scope import (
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
        rows = [binding_row("b", tv2), binding_row("a", tv1)]
        assert spec_hash(SPEC, "svc", rows) == spec_hash(SPEC, "svc", list(reversed(rows)))

    def test_spec_hash_covers_model_service_and_bindings(self):
        tool_id = uuid.uuid4()
        rows = [binding_row("a", tool_id)]
        base = spec_hash(SPEC, "svc", rows)
        assert base != spec_hash(SPEC, "svc-2", rows)
        assert base != spec_hash(SPEC, "svc", [])
        # The review-test hash also covers each tool's definition.
        assert spec_hash(SPEC, "svc", [binding_row("a", tool_id, "h1")]) != spec_hash(
            SPEC, "svc", [binding_row("a", tool_id, "h2")]
        )


# ── drift ───────────────────────────────────────────────────────────────────

_NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)


def _version(d=None, number=1, status="published", output_schema=None):
    """A stored tool version; its definition is ``d``'s, else an older one."""
    return SimpleNamespace(
        version=number,
        status=status,
        output_schema=output_schema,
        definition_hash=d.definition_hash if d is not None else "old",
    )


def _stored(d=None, name="get_usage", status="published", output_schema=None, versions=None, removed_at=None):
    """(tool, its versions newest first), as refresh passes them to plan_refresh."""
    tool = SimpleNamespace(id=uuid.uuid4(), name=name, removed_at=removed_at)
    return tool, versions or [_version(d, status=status, output_schema=output_schema)]


class TestDrift:
    def test_tool_name_is_sanitised_and_capped(self):
        assert tool_name("crm.contacts/search") == "crm_contacts_search"
        assert len(tool_name("x" * 200)) == 64

    def test_new_tool_is_planned(self):
        plan = plan_refresh([], index_discovered([_tool()]))
        assert [d.name for d in plan.new_tools] == ["get_usage"]
        assert (plan.changed, plan.removed) == ([], [])

    def test_unchanged_definition_does_nothing(self):
        d = index_discovered([_tool()])
        plan = plan_refresh([_stored(d["get_usage"])], d)
        assert (plan.new_tools, plan.changed, plan.removed) == ([], [], [])

    def test_a_change_to_a_published_tool_is_a_new_version(self):
        d = index_discovered([_tool(description="changed")])
        tool, versions = _stored()
        ((planned, open_version, base, new),) = plan_refresh([(tool, versions)], d).changed
        assert (planned, open_version, base) == (tool, None, versions[0])
        assert new.tool.description == "changed"

    def test_a_change_updates_the_version_in_review(self):
        d = index_discovered([_tool(description="changed")])
        draft, published = _version(number=2, status="draft"), _version(number=1)
        tool, versions = _stored(versions=[draft, published])
        ((_, open_version, base, _new),) = plan_refresh([(tool, versions)], d).changed
        assert open_version is draft and base is draft

    def test_an_output_schema_set_by_the_owner_is_kept(self):
        schema = {"type": "object"}
        upstream = index_discovered([_tool()])["get_usage"]
        with_schema = index_discovered([_tool().model_copy(update={"output_schema": schema})])["get_usage"]
        stored = _stored(with_schema, output_schema=schema)
        # The upstream gives no output schema: the owner's stays, nothing changed.
        assert plan_refresh([stored], {"get_usage": upstream}).changed == []

    def test_an_upstream_output_schema_wins(self):
        upstream = index_discovered([_tool().model_copy(update={"output_schema": {"type": "string"}})])
        stored = _stored(output_schema={"type": "object"})
        ((_, _, _, new),) = plan_refresh([stored], upstream).changed
        assert new.tool.output_schema == {"type": "string"}

    def test_a_tool_gone_upstream_is_removed_whatever_its_versions(self):
        published, deprecated = _stored(name="a"), _stored(name="b", status="deprecated")
        draft = _stored(name="c", status="draft")
        plan = plan_refresh([published, deprecated, draft], index_discovered([]))
        assert plan.removed == [published[0], deprecated[0], draft[0]]

    def test_a_removed_tool_is_not_removed_again(self):
        assert plan_refresh([_stored(name="gone", removed_at=_NOW)], index_discovered([])).removed == []

    def test_a_removed_tool_listed_again_is_restored(self):
        d = index_discovered([_tool()])
        tool, versions = _stored(d["get_usage"], removed_at=_NOW)
        plan = plan_refresh([(tool, versions)], d)
        assert (plan.restored, plan.changed, plan.removed) == ([tool], [], [])

    def test_a_tool_whose_versions_are_all_retired_gets_a_new_draft(self):
        d = index_discovered([_tool()])
        tool, versions = _stored(d["get_usage"], status="retired")  # same definition
        ((_, open_version, base, _new),) = plan_refresh([(tool, versions)], d).changed
        assert (open_version, base) == (None, versions[0])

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
        tool_id=uuid.uuid4(),
        tool_tenant_id=7,
        version=1,
        version_status="published",
        server_status="active",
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

    @pytest.mark.parametrize("status", ["draft", "review_failed", "deprecated", "retired"])
    def test_unpublished_tool(self, status):
        assert _codes(bindings=[_bound(version_status=status)]) == ["TOOL_NOT_PUBLISHED"]

    def test_a_tool_its_server_no_longer_lists(self):
        assert _codes(bindings=[_bound(tool_removed=True)]) == ["TOOL_NOT_PUBLISHED"]

    def test_inactive_server(self):
        assert _codes(bindings=[_bound(server_status="suspended")]) == ["TOOL_SERVER_NOT_ACTIVE"]

    def test_other_tenants_tool_reads_as_not_found_unless_its_server_is_public(self):
        assert _codes(bindings=[_bound(tool_tenant_id=8)]) == ["TOOL_NOT_FOUND"]
        assert _codes(bindings=[_bound(tool_tenant_id=8, server_public=True)]) == []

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
        codes = _codes(service=None, bindings=[_bound(version_status="draft", server_status="retired")])
        assert codes == ["MODEL_SERVICE_NOT_FOUND", "TOOL_NOT_PUBLISHED", "TOOL_SERVER_NOT_ACTIVE"]


# ── request schemas ─────────────────────────────────────────────────────────


class TestSchemas:
    def test_agent_spec_rejects_unknown_fields(self):
        with pytest.raises(PydanticValidationError):
            AgentSpec.model_validate({**SPEC, "extra": 1})

    def test_instructions_capped_at_32kb(self):
        with pytest.raises(PydanticValidationError):
            AgentSpec.model_validate({**SPEC, "instructions": "x" * (32 * 1024 + 1)})

    def test_bindings_take_no_other_fields(self):
        body = {
            "name": "usage-helper",
            "model_service_id": "svc",
            "spec": SPEC,
            "bindings": [{"tool_id": str(uuid.uuid4()), "exposed_name": "a", "approval_mode": "never"}],
        }
        with pytest.raises(PydanticValidationError):
            AgentCreate.model_validate(body)

    def test_a_new_agent_is_public_unless_asked(self):
        body = {"name": "usage-helper", "model_service_id": "svc", "spec": SPEC}
        assert AgentCreate.model_validate(body).visibility == "public"
        assert AgentCreate.model_validate({**body, "visibility": "private"}).visibility == "private"

    def test_duplicate_exposed_name_rejected_on_write(self):
        tool_id = str(uuid.uuid4())
        body = {
            "name": "usage-helper",
            "model_service_id": "svc",
            "spec": SPEC,
            "bindings": [{"tool_id": tool_id, "exposed_name": "a"}, {"tool_id": tool_id, "exposed_name": "a"}],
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

    def test_openapi_needs_doc(self):
        with pytest.raises(PydanticValidationError):
            ToolServerCreate(name="in.acme.crm", source_type="openapi", endpoint_url="https://x.example")

    def test_global_flag_alias(self):
        body = ToolServerCreate.model_validate(
            {"name": "in.acme.crm", "source_type": "mcp_remote", "endpoint_url": "https://x.example", "global": True}
        )
        assert body.is_global is True

    def test_api_key_needs_its_header(self):
        with pytest.raises(PydanticValidationError):
            ToolServerCreate(name="in.acme.crm", source_type="mcp_remote", endpoint_url="https://x.example", api_key="s")

    @pytest.mark.parametrize("header", ["X Api Key", "X-Api-Key:", ""])
    def test_auth_header_must_be_a_header_name(self, header):
        with pytest.raises(PydanticValidationError):
            ToolServerCreate(
                name="in.acme.crm", source_type="mcp_remote", endpoint_url="https://x.example", auth_header=header
            )

    def test_an_auth_scheme_needs_its_header(self):
        base = {"name": "in.acme.crm", "source_type": "mcp_remote", "endpoint_url": "https://x.example"}
        with pytest.raises(PydanticValidationError):
            ToolServerCreate(**base, auth_scheme="Bearer")
        with pytest.raises(PydanticValidationError):
            ToolServerCreate(**base, auth_header="Authorization", auth_scheme="Digest")
        body = ToolServerCreate(**base, auth_header="Authorization", auth_scheme="Bearer", api_key="t")
        assert body.config().auth_scheme == "Bearer"
        with pytest.raises(ValueError, match="auth_scheme needs auth_header"):
            server_config("mcp_remote", {"endpoint_url": "https://x.example", "auth_scheme": "Basic"})

    def test_a_server_is_public_unless_asked(self):
        body = ToolServerCreate(name="in.acme.crm", source_type="mcp_remote", endpoint_url="https://x.example")
        assert body.visibility == "public"

    def test_server_detail_has_no_key_field(self):
        assert not {"api_key", "secret", "secret_enc"} & set(ToolServerDetail.model_fields)
        assert set(CredentialState.model_fields) == {"own", "default", "owner"}

    def test_stored_config_is_checked_against_its_source_type(self):
        assert server_config("mcp_remote", {"endpoint_url": "https://x.example"}).auth_header is None
        with pytest.raises(ValueError, match="openapi_doc is required"):
            server_config("openapi", {"endpoint_url": "https://x.example"})
        with pytest.raises(PydanticValidationError):
            server_config("mcp_remote", {"endpoint_url": "https://x.example", "api_key": "s"})


# ── scope ───────────────────────────────────────────────────────────────────


def _request(headers):
    # Starlette's Headers, as on a real request: names are case-insensitive.
    return SimpleNamespace(headers=Headers(headers))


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
        assert crypto.decrypt(tool_token, b"other_context") is None
        other_token = crypto.encrypt("s3cret", b"other_context")
        assert crypto.decrypt(other_token, crypto.TOOL_CREDENTIAL_CONTEXT) is None


class TestHardeningBounds:
    def test_output_json_schema_must_be_a_valid_schema(self):
        spec = json.loads(json.dumps(SPEC))
        spec["output"] = {"json_schema": {"type": "nope"}}
        with pytest.raises(PydanticValidationError, match="output.json_schema"):
            AgentSpec.model_validate(spec)

    def test_output_and_repeat_limits_have_platform_maxima(self):
        spec = json.loads(json.dumps(SPEC))
        spec["limits"]["max_output_tokens"] = 1_000_001
        spec["limits"]["max_same_call_repeats"] = 101
        assert _codes(spec=spec) == ["LIMIT_ABOVE_PLATFORM_MAX", "LIMIT_ABOVE_PLATFORM_MAX"]

    def test_openapi_doc_size_is_capped(self):
        doc = {"openapi": "3.1.0", "paths": {}, "x-pad": "x" * (1024 * 1024)}
        with pytest.raises(PydanticValidationError, match="openapi_doc exceeds"):
            ToolServerCreate(name="in.acme.crm", source_type="openapi", endpoint_url="https://x.example", openapi_doc=doc)

    def test_a_server_with_too_many_tools_is_refused(self):
        from app.registry.services.drift import MAX_TOOLS_PER_SERVER

        tools = [DiscoveredTool(upstream_name=f"t{i}", input_schema={"type": "object"})
                 for i in range(MAX_TOOLS_PER_SERVER + 1)]
        with pytest.raises(AppError) as exc:
            index_discovered(tools)
        assert exc.value.code == "TOO_MANY_TOOLS"

    async def test_tool_bindings_per_version_are_capped(self, monkeypatch):
        from app.registry.schemas.agent import BindingIn
        from app.registry.services import agent_service

        monkeypatch.setattr(agent_service.settings, "agent_max_tools", 2)
        bindings = [BindingIn(tool_id=uuid.uuid4(), exposed_name=f"t{i}") for i in range(3)]
        with pytest.raises(ValidationError) as exc:
            await agent_service._resolve_bindings(None, 7, bindings)
        assert exc.value.code == "TOO_MANY_TOOLS"
