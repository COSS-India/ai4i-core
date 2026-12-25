"""Unit tests: egress policy, output cap, OpenAPI request building, real-socket pinning."""

import asyncio
import json
import socket
import threading

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from app.gateway.services.egress import EgressDenied, EgressPolicy, EgressSession
from app.gateway.services.mcp_client import McpError, McpSession
from app.gateway.services.openapi_adapter import OpenApiBindingError, build_request
from app.gateway.services.output import truncate_utf8


@pytest.mark.parametrize(
    "ip, blocked",
    [
        ("127.0.0.1", True),
        ("10.0.0.1", True),
        ("172.16.5.4", True),
        ("192.168.1.1", True),
        ("169.254.169.254", True),
        ("100.64.0.1", True),
        ("0.0.0.0", True),
        ("224.0.0.1", True),
        ("::1", True),
        ("fd00::1", True),
        ("fe80::1", True),
        ("::ffff:127.0.0.1", True),
        ("ff02::1", True),
        ("93.184.216.34", False),
        ("2606:4700:4700::1111", False),
    ],
)
def test_is_blocked_ip(ip, blocked):
    assert EgressPolicy().is_blocked_ip(ip) is blocked


def test_deny_cidrs():
    policy = EgressPolicy(deny_cidrs=["93.184.0.0/16"])
    assert policy.is_blocked_ip("93.184.216.34")
    assert not policy.is_blocked_ip("8.8.8.8")


def test_allow_list_host_and_port():
    policy = EgressPolicy(allow_hosts=["a.test", "b.test:8080"])
    assert policy.is_allow_listed("A.test", 443)
    assert policy.is_allow_listed("b.test", 8080)
    assert not policy.is_allow_listed("b.test", 80)


def test_scheme_checks():
    policy = EgressPolicy(allow_hosts=["local.test:80"])
    plain_http, ftp = httpx.URL("http://example.com/"), httpx.URL("ftp://example.com/")
    with pytest.raises(EgressDenied):
        policy.check_url(plain_http)
    with pytest.raises(EgressDenied):
        policy.check_url(ftp)
    policy.check_url(httpx.URL("http://local.test/"))
    policy.check_url(httpx.URL("https://example.com/"))


@pytest.mark.parametrize(
    "text, cap, expected, truncated",
    [
        ("hello", 10, "hello", False),
        ("hello", 5, "hello", False),
        ("hello", 3, "hel", True),
        ("aé", 2, "a", True),
        ("😀😀", 5, "😀", True),
        ("", 0, "", False),
    ],
)
def test_truncate_utf8(text, cap, expected, truncated):
    assert truncate_utf8(text, cap) == (expected, truncated)


def test_build_request():
    method, url, headers, query, body = build_request(
        {"method": "put", "base_url": "https://x.test/api/", "path": "/a/{id}",
         "params": {"id": "path", "tags": "query", "flag": "query", "Host": "header", "X-Mode": "header"},
         "body": True},
        {"id": "a b/c", "tags": ["x", "y"], "flag": False, "Host": "evil", "X-Mode": 3, "body": {"k": 1}, "extra": 1},
    )
    assert method == "PUT"
    assert url == "https://x.test/api/a/a%20b%2Fc"
    assert query == [("tags", "x"), ("tags", "y"), ("flag", "false")]
    assert headers == {"X-Mode": "3", "Content-Type": "application/json"}
    assert json.loads(body) == {"k": 1}


def test_build_request_missing_path_param():
    with pytest.raises(OpenApiBindingError):
        build_request({"method": "GET", "base_url": "https://x.test", "path": "/a/{id}", "params": {"id": "path"}}, {})


async def test_request_body_cap():
    from tests.gateway.conftest import fake_resolver
    from app.gateway.services.egress import RequestTooLarge

    session = EgressSession(EgressPolicy(resolver=fake_resolver), httpx.AsyncHTTPTransport, 1.0, max_body_bytes=10)
    with pytest.raises(RequestTooLarge):
        async with session.stream("POST", "https://mcp.tools.test/", headers={}, content=b"x" * 11):
            pass


# ── Real socket: pinned connect + SSE stream that stays open ──


class _LocalServerPolicy(EgressPolicy):
    """Lets a real local http server stand in for a remote https one; pinning still runs."""

    def check_url(self, url: httpx.URL) -> None:
        pass

    def is_blocked_ip(self, raw: str) -> bool:
        return raw != "127.0.0.1"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live_mcp_server():
    seen_hosts: list[str] = []
    app = FastAPI()

    @app.post("/mcp")
    async def mcp(request: Request):
        seen_hosts.append(request.headers["host"])
        message = await request.json()
        if "id" not in message:
            return StreamingResponse(iter(()), status_code=202)
        if message["method"] == "initialize":
            result = {"protocolVersion": "2025-11-25", "capabilities": {}, "serverInfo": {"name": "t", "version": "1"}}
        else:
            result = {"content": [{"type": "text", "text": "live:" + message["params"]["arguments"]["q"]}]}

        async def events():
            yield f"data: {json.dumps({'jsonrpc': '2.0', 'id': message['id'], 'result': result})}\n\n"
            # Keep the stream open: the client must stop at its response, not at EOF.
            await asyncio.sleep(30)

        return StreamingResponse(events(), media_type="text/event-stream", headers={"Mcp-Session-Id": "live"})

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        pass
    yield port, seen_hosts
    server.should_exit = True
    server.force_exit = True
    thread.join(timeout=5)


async def test_real_socket_pinned_connect_and_open_sse(live_mcp_server):
    port, seen_hosts = live_mcp_server

    async def resolver(host: str, _port: int) -> list[str]:
        assert host == "tool.example.test"
        return ["127.0.0.1"]

    policy = _LocalServerPolicy(resolver=resolver)

    async with EgressSession(policy, lambda: httpx.AsyncHTTPTransport(retries=0), 5.0, 1024) as egress:
        session = McpSession(egress, f"http://tool.example.test:{port}/mcp", {}, 1 << 20)
        async with asyncio.timeout(5):
            assert await session.initialize() == "2025-11-25"
            text, is_error = await session.call_tool("t", {"q": "ok"})
    assert (text, is_error) == ("live:ok", False)
    assert seen_hosts
    assert all(h == f"tool.example.test:{port}" for h in seen_hosts)


class _ChunkedResponse:
    def __init__(self, chunks: list[bytes]):
        self._chunks = chunks

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk


async def test_sse_event_split_across_chunks_is_read():
    message = {"jsonrpc": "2.0", "id": 1, "result": {"text": "naïve"}}
    data = b"data: " + json.dumps(message, ensure_ascii=False).encode() + b"\r\n\r\n"
    chunks = [data[i:i + 3] for i in range(0, len(data), 3)]
    session = McpSession(None, "http://tool.example.test/mcp", {}, 1 << 20)
    assert await session._read_sse(_ChunkedResponse(chunks), 1) == message


async def test_sse_stream_without_newlines_stops_at_the_cap():
    session = McpSession(None, "http://tool.example.test/mcp", {}, 1024)
    with pytest.raises(McpError, match="size limit"):
        await session._read_sse(_ChunkedResponse([b"x" * 512] * 3), 1)


def test_openapi_refs_that_fan_out_are_refused():
    from app.gateway.services.discovery import DiscoveryFailed, parse_openapi

    # Each schema refers to the next one twice: inlined, the size doubles per level.
    schemas = {f"S{i}": {"type": "object", "properties": {"a": {"$ref": f"#/components/schemas/S{i + 1}"},
                                                          "b": {"$ref": f"#/components/schemas/S{i + 1}"}}}
               for i in range(40)}
    schemas["S40"] = {"type": "string"}
    doc = {
        "openapi": "3.1.0",
        "components": {"schemas": schemas},
        "paths": {"/x": {"post": {"operationId": "x", "requestBody": {
            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/S0"}}}}}}},
    }
    with pytest.raises(DiscoveryFailed, match="too large"):
        parse_openapi(doc, "http://tool.example.test")


def test_a_large_spec_sharing_schemas_is_inlined_once_per_schema():
    from app.gateway.services.discovery import parse_openapi

    # A 300-node shared schema referenced by 4 responses of each of 300 operations: inlined
    # copy by copy that is over 360,000 nodes; each schema is walked once.
    shared = {"type": "object", "properties": {f"f{i}": {"type": "string", "description": "d"} for i in range(100)}}
    responses = {code: {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Shared"}}}}
                 for code in ("200", "400", "404", "500")}
    paths = {f"/r{i}": {"get": {"operationId": f"op{i}", "responses": responses}} for i in range(300)}
    doc = {"openapi": "3.1.0", "components": {"schemas": {"Shared": shared}}, "paths": paths}
    tools = parse_openapi(doc, "http://tool.example.test")
    assert len(tools) == 300
    assert tools[0].output_schema["properties"]["f0"] == {"type": "string", "description": "d"}


def test_a_recursive_schema_is_cut_at_its_first_repeat():
    from app.gateway.services.discovery import parse_openapi

    node = {"type": "object", "properties": {"child": {"$ref": "#/components/schemas/Node"}}}
    body = {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Node"}}}}
    doc = {"openapi": "3.1.0", "components": {"schemas": {"Node": node}},
           "paths": {"/a": {"post": {"operationId": "a", "requestBody": body}},
                     "/b": {"post": {"operationId": "b", "requestBody": body}}}}
    a, b = parse_openapi(doc, "http://tool.example.test")
    expected = {"type": "object", "properties": {"child": {}}}
    assert a.input_schema["properties"]["body"] == expected
    assert b.input_schema["properties"]["body"] == expected


# ── Compressed responses, MCP list cap, SSE without newlines ──


def _mock_egress(handler) -> EgressSession:
    from tests.gateway.conftest import fake_resolver

    return EgressSession(EgressPolicy(resolver=fake_resolver), lambda: httpx.MockTransport(handler), 5.0, 1024)


async def test_egress_asks_for_identity_encoding_whatever_the_caller_sent():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("accept-encoding"))
        return httpx.Response(200, text="ok")

    async with _mock_egress(handler) as egress:
        async with egress.stream("GET", "https://mcp.tools.test/", headers={"accept-encoding": "gzip, br"}) as r:
            await r.aread()
    assert seen == ["identity"]


@pytest.mark.parametrize("encoding", ["gzip", "br", "zstd"])
async def test_egress_refuses_a_compressed_response_before_decoding_it(encoding):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"\x00" * 16, headers={"Content-Encoding": encoding})

    async with _mock_egress(handler) as egress:
        with pytest.raises(httpx.DecodingError):
            async with egress.stream("GET", "https://mcp.tools.test/", headers={}):
                pass


async def test_list_tools_stops_reading_pages_past_the_server_tool_cap():
    from app.core.limits import TOOL_SERVER_MAX_TOOLS

    pages = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal pages
        pages += 1
        message = json.loads(request.content)
        tools = [{"name": f"t{pages}_{i}"} for i in range(200)]
        body = {"jsonrpc": "2.0", "id": message["id"], "result": {"tools": tools, "nextCursor": f"c{pages}"}}
        return httpx.Response(200, json=body)

    async with _mock_egress(handler) as egress:
        tools = await McpSession(egress, "https://mcp.tools.test/mcp", {}, 1 << 20).list_tools()
    assert len(tools) > TOOL_SERVER_MAX_TOOLS
    assert pages == TOOL_SERVER_MAX_TOOLS // 200 + 1


async def test_sse_event_sent_without_newlines_until_the_last_chunk_is_read():
    message = {"jsonrpc": "2.0", "id": 1, "result": {"text": "x" * 500}}
    data = b"data: " + json.dumps(message).encode()
    chunks = [data[i:i + 7] for i in range(0, len(data), 7)] + [b"\n\n"]
    session = McpSession(None, "http://tool.example.test/mcp", {}, 1 << 20)
    assert await session._read_sse(_ChunkedResponse(chunks), 1) == message
