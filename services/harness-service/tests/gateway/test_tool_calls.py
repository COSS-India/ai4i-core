"""POST /internal/v1/tool-calls."""

import base64
import json

import pytest

from tests.gateway.conftest import (
    AGENT_VERSION_ID,
    PUBLIC_IP,
    RUN_ID,
    RUN_TOKEN,
    SPAN_EXPORTER,
    TENANT_ID,
    make_binding,
    openapi_binding,
)


def _mcp_requests(env, method):
    return [r for r in env.mcp.requests if r["body"].get("method") == method]


# ── Auth ──


async def test_missing_bearer_is_401(env):
    resp = await env.client.post("/internal/v1/tool-calls", json={})
    assert resp.status_code == 401
    assert env.internal.auth_calls == []


async def test_auth_rejection_passes_through(env):
    env.internal.auth_status = 401
    resp = await env.call("echo", {"text": "hi"})
    assert resp.status_code == 401
    assert resp.json() == {"detail": {"code": "TOKEN_REVOKED"}}


async def test_validate_call_shape(env):
    env.internal.bindings["echo"] = make_binding()
    await env.call("echo", {"text": "hi"})
    (req,) = env.internal.auth_calls
    assert req.headers["authorization"] == f"Bearer {RUN_TOKEN}"
    assert req.headers["x-original-method"] == "POST"
    assert req.headers["x-original-uri"] == "/internal/v1/tool-calls"


async def test_non_run_token_is_403(env):
    env.internal.auth_headers["X-Auth-Type"] = "api_key"
    resp = await env.call("echo", {"text": "hi"})
    assert resp.status_code == 403


async def test_run_id_mismatch_is_403(env):
    env.internal.bindings["echo"] = make_binding()
    resp = await env.call("echo", {"text": "hi"}, run_id="99999999-9999-9999-9999-999999999999")
    assert resp.status_code == 403
    assert env.internal.binding_calls == []
    assert env.mcp.requests == []


async def test_every_call_is_validated_binding_is_cached(env):
    # Validation is uncached so revocation and budget apply to the very next call.
    env.internal.bindings["echo"] = make_binding()
    for _ in range(3):
        assert (await env.call("echo", {"text": "hi"})).json()["status"] == "ok"
    assert len(env.internal.auth_calls) == 3
    assert len(env.internal.binding_calls) == 1
    assert env.internal.binding_calls == [(TENANT_ID, AGENT_VERSION_ID, "echo")]


async def test_revoked_run_is_refused_on_the_next_call(env):
    env.internal.bindings["echo"] = make_binding()
    assert (await env.call("echo", {"text": "hi"})).json()["status"] == "ok"
    sent = len(env.mcp.requests)
    env.internal.auth_status = 401
    assert (await env.call("echo", {"text": "hi"})).status_code == 401
    assert len(env.mcp.requests) == sent


async def test_budget_exhausted_429_passes_through(env):
    env.internal.bindings["echo"] = make_binding()
    env.internal.auth_status = 429
    resp = await env.call("echo", {"text": "hi"})
    assert resp.status_code == 429
    assert env.mcp.requests == []


# ── MCP ──


@pytest.mark.parametrize("sse", [False, True])
async def test_mcp_happy_path(env, sse):
    env.mcp.sse = sse
    env.internal.bindings["say"] = make_binding()
    resp = await env.call("say", {"text": "hi"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["content"] == '{"text": "hi"}\ndone'
    assert body["truncated"] is False
    assert body["error_code"] is None
    assert isinstance(body["latency_ms"], int)

    methods = [r["body"]["method"] for r in env.mcp.requests]
    assert methods == ["initialize", "notifications/initialized", "tools/call"]
    init, notified, call = env.mcp.requests
    assert "mcp-session-id" not in init["headers"]
    assert "text/event-stream" in init["headers"]["accept"]
    for later in (notified, call):
        assert later["headers"]["mcp-session-id"] == "sess-1"
        assert later["headers"]["mcp-protocol-version"] == "2025-11-25"
    assert call["body"]["params"] == {"name": "echo", "arguments": {"text": "hi"}}


async def test_mcp_negotiates_2025_06_18(env):
    env.mcp.server_version = "2025-06-18"
    env.mcp.session_id = None
    env.internal.bindings["say"] = make_binding()
    assert (await env.call("say", {"text": "hi"})).json()["status"] == "ok"
    call = _mcp_requests(env, "tools/call")[0]
    assert call["headers"]["mcp-protocol-version"] == "2025-06-18"
    assert "mcp-session-id" not in call["headers"]


async def test_mcp_unsupported_version_is_upstream_error(env):
    env.mcp.server_version = "2024-11-05"
    env.internal.bindings["say"] = make_binding()
    body = (await env.call("say", {"text": "hi"})).json()
    assert body["status"] == "error"
    assert body["error_code"] == "UPSTREAM_ERROR"


async def test_mcp_is_error_returns_error_status(env):
    env.internal.bindings["fail"] = make_binding(upstream_name="fail")
    body = (await env.call("fail", {"text": "x"})).json()
    assert body == {**body, "status": "error", "content": "boom", "error_code": "UPSTREAM_ERROR"}


async def test_a_huge_mcp_error_message_is_cut_to_max_output_bytes(env):
    env.internal.bindings["huge"] = make_binding(upstream_name="huge_error", max_output_bytes=1024)
    body = (await env.call("huge", {"text": "x"})).json()
    assert body["error_code"] == "UPSTREAM_ERROR"
    assert len(body["content"].encode()) <= 1024


async def test_an_unreachable_server_is_upstream_unreachable(env):
    env.internal.bindings["say"] = make_binding(server={"endpoint_url": "https://down.tools.test/mcp"})
    body = (await env.call("say", {"text": "hi"})).json()
    assert body == {**body, "status": "error", "error_code": "UPSTREAM_UNREACHABLE"}


async def test_upstream_timeout(env):
    env.internal.bindings["slow"] = make_binding(upstream_name="slow", timeout_ms=200)
    body = (await env.call("slow", {"text": "x"})).json()
    assert body["status"] == "error"
    assert body["error_code"] == "UPSTREAM_TIMEOUT"


# ── OpenAPI ──


async def test_openapi_happy_path_get(env):
    env.internal.bindings["get_item"] = openapi_binding(
        "/items/{item_id}", params={"item_id": "path", "q": "query", "X-Trace": "header"}
    )
    body = (await env.call("get_item", {"item_id": "a b", "q": "x&y", "X-Trace": "t1"})).json()
    assert body["status"] == "ok"
    assert json.loads(body["content"]) == {"id": "a b", "q": "x&y"}
    req = env.api.requests[-1]
    assert req["path"] == "/items/a b"
    assert req["query"] == "q=x%26y"
    assert req["headers"]["x-trace"] == "t1"


async def test_openapi_json_body(env):
    env.internal.bindings["create"] = openapi_binding("/items", method="POST", body=True)
    body = (await env.call("create", {"body": {"name": "n", "n": 1}})).json()
    assert body["status"] == "ok"
    assert json.loads(body["content"]) == {"created": {"name": "n", "n": 1}}
    req = env.api.requests[-1]
    assert req["headers"]["content-type"] == "application/json"


async def test_openapi_non_2xx_is_upstream_error(env):
    env.internal.bindings["fail"] = openapi_binding("/fail")
    body = (await env.call("fail")).json()
    assert body["status"] == "error"
    assert body["error_code"] == "UPSTREAM_ERROR"
    assert body["content"].startswith("HTTP 500")
    assert "broken" in body["content"]


# ── Pipeline checks ──


async def test_invalid_arguments(env):
    env.internal.bindings["say"] = make_binding()
    body = (await env.call("say", {"text": 5})).json()
    assert body["status"] == "error"
    assert body["error_code"] == "INVALID_ARGUMENTS"
    assert "text" in body["content"]
    assert "string" in body["content"]
    assert env.mcp.requests == []


async def test_missing_required_argument(env):
    env.internal.bindings["say"] = make_binding()
    body = (await env.call("say", {})).json()
    assert body["error_code"] == "INVALID_ARGUMENTS"
    assert "'text' is a required property" in body["content"]


async def test_local_schema_refs_are_validated(env):
    schema = {
        "type": "object",
        "properties": {"text": {"$ref": "#/$defs/t"}},
        "$defs": {"t": {"type": "string"}},
    }
    env.internal.bindings["say"] = make_binding(input_schema=schema)
    body = (await env.call("say", {"text": 5})).json()
    assert body["error_code"] == "INVALID_ARGUMENTS"
    assert "string" in body["content"]


@pytest.mark.parametrize("ref", ["file:///etc/passwd", "http://169.254.169.254/schema.json"])
async def test_external_schema_ref_is_not_fetched(env, ref):
    schema = {"type": "object", "properties": {"text": {"$ref": ref}}}
    env.internal.bindings["say"] = make_binding(input_schema=schema)
    body = (await env.call("say", {"text": "hi"})).json()
    assert (body["status"], body["error_code"]) == ("error", "INVALID_ARGUMENTS")
    assert "unresolvable" in body["content"]
    assert env.mcp.requests == []


async def test_model_arguments_are_sent_as_given(env):
    env.internal.bindings["say"] = make_binding()
    body = (await env.call("say", {"text": "hi", "tenant_id": 999})).json()
    assert body["status"] == "ok"
    assert _mcp_requests(env, "tools/call")[0]["body"]["params"]["arguments"] == {"text": "hi", "tenant_id": 999}


@pytest.mark.parametrize(
    "overrides, code",
    [
        ({"tool_status": "draft"}, "TOOL_NOT_PUBLISHED"),
        ({"tool_status": "review_failed"}, "TOOL_NOT_PUBLISHED"),
        ({"tool_status": "disabled"}, "TOOL_NOT_PUBLISHED"),
        ({"tool_removed": True}, "TOOL_NOT_PUBLISHED"),
        ({"server": {"status": "suspended"}}, "TOOL_SUSPENDED"),
        ({"agent_status": "suspended"}, "AGENT_SUSPENDED"),
        ({"agent_version_status": "retired"}, "AGENT_VERSION_NOT_PUBLISHED"),
        # The server takes a key and the run's tenant has none (and no default is set).
        ({"server": {"auth_header": "X-Api-Key"}}, "TOOL_CREDENTIAL_MISSING"),
    ],
)
async def test_status_checks(env, overrides, code):
    env.internal.bindings["say"] = make_binding(**overrides)
    resp = await env.call("say", {"text": "hi"})
    assert resp.status_code == 200
    body = resp.json()
    assert (body["status"], body["error_code"]) == ("error", code)
    assert env.mcp.requests == []


async def test_a_published_write_tool_is_callable(env):
    # The review is the human decision: a published write tool needs nothing more.
    env.internal.bindings["say"] = make_binding(side_effect="write")
    assert (await env.call("say", {"text": "hi"})).json()["status"] == "ok"


async def test_a_deprecated_agent_version_is_callable(env):
    env.internal.bindings["say"] = make_binding(agent_version_status="deprecated")
    assert (await env.call("say", {"text": "hi"})).json()["status"] == "ok"


async def test_unbound_tool(env):
    body = (await env.call("nothing", {})).json()
    assert body["error_code"] == "TOOL_NOT_BOUND"


async def test_tool_no_longer_shared_is_a_tool_error_not_an_outage(env):
    env.internal.bindings["say"] = make_binding()
    env.internal.not_shared.add("say")
    r = await env.call("say", {"text": "hi"})
    assert r.status_code == 200
    body = r.json()
    assert (body["status"], body["error_code"]) == ("error", "TOOL_NOT_SHARED")
    assert "no longer shared" in body["content"]
    # Not cached: sharing it again works on the next call.
    env.internal.not_shared.clear()
    assert (await env.call("say", {"text": "hi"})).json()["status"] == "ok"


async def test_any_other_403_from_the_registry_is_an_outage(env):
    env.internal.bindings["say"] = make_binding()
    env.internal.binding_status = 403
    r = await env.call("say", {"text": "hi"})
    assert r.status_code == 503
    assert r.json()["error_code"] == "REGISTRY_UNAVAILABLE"


# ── Credentials ──


@pytest.mark.parametrize(
    "credential, header, expected",
    [
        ({"header_name": "Authorization", "secret": "Bearer s3cret"}, "authorization", "Bearer s3cret"),
        ({"header_name": "X-Api-Key", "secret": "k1"}, "x-api-key", "k1"),
        ({"header_name": "Authorization", "scheme": "Bearer", "secret": "s3cret"}, "authorization", "Bearer s3cret"),
        (
            {"header_name": "Authorization", "scheme": "Basic", "secret": "user:pw"},
            "authorization",
            "Basic " + base64.b64encode(b"user:pw").decode(),
        ),
    ],
)
async def test_credential_injection_mcp(env, credential, header, expected):
    env.internal.bindings["say"] = make_binding(
        credential=credential, server={"auth_header": credential["header_name"]}
    )
    assert (await env.call("say", {"text": "hi"})).json()["status"] == "ok"
    for request in env.mcp.requests:
        assert request["headers"][header] == expected
        assert RUN_TOKEN not in json.dumps(request["headers"])


async def test_inbound_auth_never_forwarded(env):
    env.internal.bindings["get_item"] = openapi_binding(
        "/items/{item_id}", params={"item_id": "path", "Authorization": "header"}
    )
    resp = await env.client.post(
        "/internal/v1/tool-calls",
        json={"run_id": RUN_ID, "tool_call_id": "c", "exposed_name": "get_item",
              "arguments": {"item_id": "1", "Authorization": "Bearer forged"}},
        headers={"Authorization": f"Bearer {RUN_TOKEN}", "X-Api-Key": "caller-key", "Cookie": "s=1"},
    )
    assert resp.json()["status"] == "ok"
    headers = env.api.requests[-1]["headers"]
    assert "authorization" not in headers
    assert "x-api-key" not in headers
    assert "cookie" not in headers
    assert "x-internal-service-token" not in headers
    assert RUN_TOKEN not in json.dumps(headers)


# ── Output cap ──


async def test_truncation_is_utf8_safe(env):
    # 100 × "é" = 200 bytes; cap at 51 must not split a 2-byte character.
    env.internal.bindings["big"] = make_binding(upstream_name="big", max_output_bytes=51)
    body = (await env.call("big", {"text": "x"})).json()
    assert body["status"] == "ok"
    assert body["truncated"] is True
    assert body["content"] == "é" * 25
    assert len(body["content"].encode()) <= 51


# ── Egress ──


async def test_connects_to_pinned_ip_with_original_host(env):
    env.internal.bindings["say"] = make_binding()
    await env.call("say", {"text": "hi"})
    for entry in env.upstream_log:
        assert entry["url"].startswith(f"https://{PUBLIC_IP}/")
        assert entry["host"] == "mcp.tools.test"
        assert entry["sni"] == "mcp.tools.test"


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://127.0.0.1/mcp",
        "https://169.254.169.254/mcp",
        "https://10.0.0.8/mcp",
        "https://loopback.tools.test/mcp",
        "https://metadata.tools.test/mcp",
        "https://private.tools.test/mcp",
        "https://mixed.tools.test/mcp",
        "https://[::1]/mcp",
        "https://[::ffff:10.0.0.1]/mcp",
        "https://100.64.0.1/mcp",
        "http://mcp.tools.test/mcp",
    ],
)
async def test_egress_denied(env, endpoint):
    env.internal.bindings["say"] = make_binding(server={"endpoint_url": endpoint})
    body = (await env.call("say", {"text": "hi"})).json()
    assert (body["status"], body["error_code"]) == ("error", "EGRESS_DENIED")
    assert env.upstream_log == []


async def test_redirect_to_metadata_is_denied(env):
    env.internal.bindings["r"] = openapi_binding("/redirect/metadata")
    body = (await env.call("r")).json()
    assert body["error_code"] == "EGRESS_DENIED"
    assert [e["host"] for e in env.upstream_log] == ["api.tools.test"]


async def test_same_origin_redirect_is_followed(env):
    env.internal.bindings["r"] = openapi_binding(
        "/redirect/same", credential={"header_name": "Authorization", "secret": "Bearer s"}
    )
    body = (await env.call("r")).json()
    assert body["status"] == "ok"
    assert json.loads(body["content"])["id"] == "42"
    assert env.api.requests[-1]["headers"]["authorization"] == "Bearer s"


async def test_cross_origin_redirect_drops_credential(env):
    env.internal.bindings["r"] = openapi_binding(
        "/redirect/other", credential={"header_name": "X-Api-Key", "secret": "k"}
    )
    body = (await env.call("r")).json()
    assert body["status"] == "ok"
    first, second = env.upstream_log
    assert first["headers"]["x-api-key"] == "k"
    assert second["host"] == "other.tools.test"
    assert second["url"].startswith("https://93.184.216.36/")
    assert "x-api-key" not in second["headers"]


async def test_redirect_limit(env):
    env.internal.bindings["r"] = openapi_binding("/redirect/loop")
    body = (await env.call("r")).json()
    assert body["error_code"] == "EGRESS_DENIED"
    assert len(env.upstream_log) == 4


@pytest.mark.parametrize("settings_overrides", [{"egress_allow_hosts": "loopback.tools.test:80"}])
async def test_allow_hosts_bypass(env, settings_overrides):
    # Allow-listed host: http allowed, no IP check, no IP rewrite.
    env.internal.bindings["get_item"] = openapi_binding("/items/{item_id}", params={"item_id": "path"})
    env.internal.bindings["get_item"]["http_binding"]["base_url"] = "http://loopback.tools.test"
    body = (await env.call("get_item", {"item_id": "5"})).json()
    assert body["status"] == "ok", body
    assert env.upstream_log[-1]["url"] == "http://loopback.tools.test/items/5"


async def test_allow_hosts_port_must_match(env):
    env.internal.bindings["get_item"] = openapi_binding("/items/{item_id}", params={"item_id": "path"})
    env.internal.bindings["get_item"]["http_binding"]["base_url"] = "http://loopback.tools.test"
    body = (await env.call("get_item", {"item_id": "5"})).json()
    assert body["error_code"] == "EGRESS_DENIED"


# ── Tracing ──


async def test_execute_tool_span(env):
    env.internal.bindings["say"] = make_binding()
    await env.call("say", {"text": "secret-arg"}, tool_call_id="tc-9")
    (span,) = [s for s in SPAN_EXPORTER.get_finished_spans() if s.name.startswith("execute_tool")]
    assert span.name == "execute_tool say"
    attrs = dict(span.attributes)
    assert attrs["gen_ai.tool.name"] == "say"
    assert attrs["gen_ai.tool.call.id"] == "tc-9"
    assert attrs["ai4i.run_id"] == RUN_ID
    assert attrs["ai4i.tenant_id"] == TENANT_ID
    # Required for KafkaSpanExporter to export the span at all.
    assert attrs["correlation_id"]
    assert attrs["tenantId"] == str(TENANT_ID)
    assert "error.type" not in attrs
    assert "secret-arg" not in json.dumps(attrs)


async def test_execute_tool_span_error_type(env):
    env.internal.bindings["say"] = make_binding(tool_status="draft")
    await env.call("say", {"text": "x"})
    (span,) = [s for s in SPAN_EXPORTER.get_finished_spans() if s.name.startswith("execute_tool")]
    assert span.attributes["error.type"] == "TOOL_NOT_PUBLISHED"
    assert span.attributes["ai4i.tool_id"] == "55555555-5555-5555-5555-555555555555"


async def test_log_line_has_no_arguments_or_content(env, caplog):
    env.internal.bindings["say"] = make_binding()
    with caplog.at_level("INFO"):
        await env.call("say", {"text": "secret-arg"})
    records = [r for r in caplog.records if r.getMessage() == "tool call completed"]
    assert len(records) == 1
    context = records[0].context
    assert context["tenant_id"] == TENANT_ID
    assert context["run_id"] == RUN_ID
    assert context["tool_id"] == "55555555-5555-5555-5555-555555555555"
    assert context["status"] == "ok"
    assert "secret-arg" not in json.dumps(context)


# ── Registry outage ──


@pytest.mark.parametrize("status", [500, 503])
async def test_registry_error_is_503_and_nothing_is_called(env, status):
    env.internal.bindings["say"] = make_binding()
    env.internal.binding_status = status
    resp = await env.call("say", {"text": "hi"})
    assert resp.status_code == 503
    assert resp.json()["error_code"] == "REGISTRY_UNAVAILABLE"
    assert env.mcp.requests == []


async def test_contract_mismatch_is_503_and_logged(env, caplog):
    binding = make_binding()
    binding["timeout_ms"] = "soon"
    binding["credential"] = {"header_name": "Authorization", "secret": ["s3cr3t-value"]}  # invalid: the error is about the secret
    env.internal.bindings["say"] = binding
    resp = await env.call("say", {"text": "hi"})
    assert resp.status_code == 503
    assert env.mcp.requests == []
    assert any("timeout_ms" in r.getMessage() for r in caplog.records if r.levelname == "ERROR")
    assert "Traceback" in caplog.text
    assert "s3cr3t-value" not in caplog.text


# ── OpenAPI path safety ──


@pytest.mark.parametrize("value", ["..", ".", ""])
async def test_openapi_path_traversal_is_rejected(env, value):
    env.internal.bindings["get_item"] = openapi_binding("/v1/items/{id}", params={"id": "path"})
    body = (await env.call("get_item", {"id": value})).json()
    assert (body["status"], body["error_code"]) == ("error", "INVALID_ARGUMENTS")
    assert env.api.requests == []


async def test_openapi_dot_segments_behind_slashes_are_rejected(env):
    env.internal.bindings["get_item"] = openapi_binding("/v1/items/{id}", params={"id": "path"})
    for value in ("../admin/delete", "a/../../admin", "x\\..\\y"):
        body = (await env.call("get_item", {"id": value})).json()
        assert body["error_code"] == "INVALID_ARGUMENTS", value
    assert env.api.requests == []


async def test_openapi_encoded_slash_value_is_sent(env):
    env.internal.bindings["get_item"] = openapi_binding("/v1/items/{id}", params={"id": "path"})
    await env.call("get_item", {"id": "a/b"})
    (req,) = env.api.requests
    assert req["path"] == "/v1/items/a/b"  # sent as one segment, a%2Fb; the test server decodes it


# ── Output schema ──


async def test_output_matching_the_output_schema_is_returned(env):
    env.internal.bindings["get_item"] = openapi_binding(
        "/items/{item_id}",
        params={"item_id": "path"},
        output_schema={"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
    )
    body = (await env.call("get_item", {"item_id": "7"})).json()
    assert (body["status"], body["error_code"]) == ("ok", None)
    assert json.loads(body["content"])["id"] == "7"


async def test_output_breaking_the_output_schema_is_an_error(env):
    env.internal.bindings["get_item"] = openapi_binding(
        "/items/{item_id}",
        params={"item_id": "path"},
        output_schema={"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id", "name"]},
    )
    body = (await env.call("get_item", {"item_id": "7"})).json()
    assert (body["status"], body["error_code"]) == ("error", "OUTPUT_SCHEMA_MISMATCH")
    assert "'name' is a required property" in body["content"]
    assert "id: '7' is not of type 'integer'" in body["content"]


async def test_plain_text_output_is_checked_as_a_string(env):
    # The MCP echo answers with text that isn't JSON: a string schema fits it.
    env.internal.bindings["text"] = make_binding(output_schema={"type": "string"})
    assert (await env.call("text", {"text": "hi"})).json()["status"] == "ok"
    env.internal.bindings["obj"] = make_binding(output_schema={"type": "object"})
    assert (await env.call("obj", {"text": "hi"})).json()["error_code"] == "OUTPUT_SCHEMA_MISMATCH"


async def test_an_upstream_error_is_not_checked_against_the_output_schema(env):
    env.internal.bindings["fail"] = openapi_binding("/fail", output_schema={"type": "object", "required": ["x"]})
    body = (await env.call("fail")).json()
    assert body["error_code"] == "UPSTREAM_ERROR"
