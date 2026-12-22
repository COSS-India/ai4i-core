"""Tool discovery as the registry runs it (app/registry/services/discovery.py)
through the gateway's discoverer: egress checks, MCP paging, OpenAPI mapping."""

from types import SimpleNamespace

import pytest
from ai4i_core.exceptions import AppError

from app.registry.services import discovery


async def _discover(env, body):
    """The discovery result in the shape of an HTTP answer: 200 and the tools, or the error's status and code."""
    args = {"openapi_doc": None, "credential": None, **body}
    try:
        result = await discovery.discover(env.state.discoverer, **args)
    except AppError as exc:
        error = {"error_code": exc.code, "message": exc.message}
        return SimpleNamespace(status_code=exc.status_code, json=lambda: error)
    data = result.model_dump(mode="json")
    return SimpleNamespace(status_code=200, json=lambda: data)


# ── MCP ──


async def test_discover_mcp_paginates_and_maps_read_only_hint(env):
    env.mcp.sse = True
    env.mcp.pages = [
        [
            {"name": "search", "description": "Search", "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}},
             "annotations": {"readOnlyHint": True}},
            {"name": "delete", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": False}},
        ],
        [
            {"name": "update", "inputSchema": {"type": "object"},
             "outputSchema": {"type": "object", "properties": {"ok": {"type": "boolean"}}}},
            {"name": "hinted_destructive", "inputSchema": {"type": "object"},
             "annotations": {"destructiveHint": True}},
        ],
    ]
    resp = await _discover(
        env,
        {"source_type": "mcp_remote", "endpoint_url": "https://mcp.tools.test/mcp",
         "credential": {"kind": "bearer", "header_name": None, "secret": "tok"}},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["protocol_version"] == "2025-11-25"
    tools = {t["upstream_name"]: t for t in body["tools"]}
    assert list(tools) == ["search", "delete", "update", "hinted_destructive"]
    assert tools["search"]["side_effect"] == "read"
    assert tools["search"]["description"] == "Search"
    assert tools["search"]["input_schema"]["properties"]["q"] == {"type": "string"}
    assert tools["delete"]["side_effect"] == "write"
    assert tools["update"]["side_effect"] == "write"
    assert tools["update"]["output_schema"] == {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    assert tools["hinted_destructive"]["side_effect"] == "write"
    assert all(t["http_binding"] is None for t in body["tools"])

    lists = [r for r in env.mcp.requests if r["body"].get("method") == "tools/list"]
    assert [r["body"]["params"] for r in lists] == [{}, {"cursor": "1"}]
    assert all(r["headers"]["authorization"] == "Bearer tok" for r in env.mcp.requests)


async def test_discover_mcp_egress_denied(env):
    resp = await _discover(env, {"source_type": "mcp_remote", "endpoint_url": "https://169.254.169.254/mcp"})
    assert resp.status_code == 422
    assert resp.json()["error_code"] == "EGRESS_DENIED"


@pytest.mark.parametrize("field", ["inputSchema", "outputSchema"])
async def test_discover_mcp_rejects_external_schema_ref(env, field):
    schema = {"type": "object", "properties": {"x": {"$ref": "file:///etc/passwd"}}}
    env.mcp.pages = [[{"name": "bad", "inputSchema": {"type": "object"}, field: schema}]]
    resp = await _discover(env, {"source_type": "mcp_remote", "endpoint_url": "https://mcp.tools.test/mcp"})
    assert resp.status_code == 422
    assert resp.json()["error_code"] == "DISCOVERY_FAILED"


async def test_discover_mcp_allows_local_schema_ref(env):
    schema = {"type": "object", "properties": {"x": {"$ref": "#/$defs/s"}}, "$defs": {"s": {"type": "string"}}}
    env.mcp.pages = [[{"name": "ok", "inputSchema": schema}]]
    resp = await _discover(env, {"source_type": "mcp_remote", "endpoint_url": "https://mcp.tools.test/mcp"})
    assert resp.status_code == 200, resp.text


async def test_discover_mcp_failure(env):
    env.mcp.server_version = "1999-01-01"
    resp = await _discover(env, {"source_type": "mcp_remote", "endpoint_url": "https://mcp.tools.test/mcp"})
    assert resp.status_code == 422
    assert resp.json()["error_code"] == "DISCOVERY_FAILED"


# ── OpenAPI ──

OPENAPI_DOC = {
    "openapi": "3.1.0",
    "info": {"title": "t", "version": "1"},
    "paths": {
        "/items/{item_id}": {
            "parameters": [{"name": "item_id", "in": "path", "required": True, "schema": {"type": "string"}}],
            "get": {
                "operationId": "getItem",
                "summary": "Get an item",
                "parameters": [
                    {"name": "verbose", "in": "query", "schema": {"type": "boolean"}, "description": "More detail"},
                    {"name": "X-Region", "in": "header", "required": True, "schema": {"type": "string"}},
                    {"name": "session", "in": "cookie", "schema": {"type": "string"}},
                ],
                "responses": {
                    "200": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Item"}}}}
                },
            },
            "delete": {"operationId": "deleteItem", "responses": {"204": {"description": "gone"}}},
            "head": {"operationId": "headItem", "responses": {"200": {"description": "ok"}}},
        },
        "/items": {
            "post": {
                "operationId": "createItem",
                "description": "Create an item",
                "requestBody": {"$ref": "#/components/requestBodies/NewItem"},
                "responses": {"201": {"description": "created"}},
            },
            "get": {"summary": "no operationId, skipped", "responses": {"200": {"description": "ok"}}},
        },
    },
    "components": {
        "schemas": {
            "Item": {"type": "object", "properties": {"id": {"type": "string"}, "child": {"$ref": "#/components/schemas/Item"}}},
            "NewItem": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
        },
        "requestBodies": {
            "NewItem": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/NewItem"}}}}
        },
    },
}


async def test_discover_openapi(env):
    resp = await _discover(
        env, {"source_type": "openapi", "endpoint_url": "https://api.tools.test/v1", "openapi_doc": OPENAPI_DOC}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["protocol_version"] is None
    tools = {t["upstream_name"]: t for t in body["tools"]}
    assert set(tools) == {"getItem", "deleteItem", "headItem", "createItem"}

    get_item = tools["getItem"]
    assert get_item["side_effect"] == "read"
    assert get_item["description"] == "Get an item"
    assert get_item["http_binding"] == {
        "method": "GET", "base_url": "https://api.tools.test/v1", "path": "/items/{item_id}",
        "params": {"item_id": "path", "verbose": "query", "X-Region": "header"}, "body": False,
    }
    schema = get_item["input_schema"]
    assert schema["type"] == "object"
    assert schema["properties"]["item_id"] == {"type": "string"}
    assert schema["properties"]["verbose"] == {"type": "boolean", "description": "More detail"}
    assert "session" not in schema["properties"]
    assert sorted(schema["required"]) == ["X-Region", "item_id"]
    assert get_item["output_schema"]["properties"]["id"] == {"type": "string"}
    assert get_item["output_schema"]["properties"]["child"] == {}  # recursive $ref

    assert tools["deleteItem"]["side_effect"] == "write"
    assert tools["deleteItem"]["input_schema"]["required"] == ["item_id"]
    assert tools["headItem"]["side_effect"] == "read"

    create = tools["createItem"]
    assert create["side_effect"] == "write"
    assert create["http_binding"]["body"] is True
    assert create["http_binding"]["method"] == "POST"
    assert create["input_schema"] == {
        "type": "object",
        "properties": {"body": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
        "required": ["body"],
    }


async def test_discovered_openapi_tool_is_callable(env):
    """A discovered binding drives the call path end to end."""
    from tests.gateway.conftest import make_binding

    resp = await _discover(
        env, {"source_type": "openapi", "endpoint_url": "https://api.tools.test", "openapi_doc": OPENAPI_DOC}
    )
    tool = {t["upstream_name"]: t for t in resp.json()["tools"]}["getItem"]
    env.internal.bindings["get_item"] = make_binding(
        upstream_name=tool["upstream_name"], input_schema=tool["input_schema"], http_binding=tool["http_binding"],
        server={"source_type": "openapi", "endpoint_url": "https://api.tools.test", "protocol_version": None},
    )
    body = (await env.call("get_item", {"item_id": "7", "verbose": True, "X-Region": "in"})).json()
    assert body["status"] == "ok", body
    req = env.api.requests[-1]
    assert req["path"] == "/items/7"
    assert req["query"] == "verbose=true"
    assert req["headers"]["x-region"] == "in"


async def test_discover_openapi_requires_doc(env):
    resp = await _discover(env, {"source_type": "openapi", "endpoint_url": "https://api.tools.test"})
    assert resp.status_code == 422
    assert resp.json()["error_code"] == "DISCOVERY_FAILED"


async def test_discover_openapi_egress_denied(env):
    resp = await _discover(
        env, {"source_type": "openapi", "endpoint_url": "https://private.tools.test", "openapi_doc": OPENAPI_DOC}
    )
    assert resp.status_code == 422
    assert resp.json()["error_code"] == "EGRESS_DENIED"


async def test_discover_openapi_external_ref_fails(env):
    doc = {"paths": {"/x": {"get": {"operationId": "x", "parameters": [{"$ref": "other.yaml#/p"}]}}}}
    resp = await _discover(env, {"source_type": "openapi", "endpoint_url": "https://api.tools.test", "openapi_doc": doc})
    assert resp.status_code == 422
    assert resp.json()["error_code"] == "DISCOVERY_FAILED"
