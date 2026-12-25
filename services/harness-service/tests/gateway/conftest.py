"""Fixtures: in-process MCP and OpenAPI upstreams, mocked auth-service and registry, span capture."""

import asyncio
import json
import os
import sys
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable, Optional

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

_SERVICE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _SERVICE_ROOT not in sys.path:
    sys.path.insert(0, _SERVICE_ROOT)

from ai4i_core.logging import RequestMiddleware  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.gateway.routes import tool_calls  # noqa: E402
from app.gateway.services.egress import EgressDenied  # noqa: E402
from app.gateway.state import build_state  # noqa: E402
from app.python_runner.app import create_app as create_runner_app  # noqa: E402
from app.python_runner.config import RunnerSettings  # noqa: E402
# The process-wide TracerProvider is installed once, by tests/conftest.py (a
# parent conftest, loaded first) — reuse its exporter rather than racing it to
# install a second one (opentelemetry.trace.set_tracer_provider is a no-op
# after the first call).
from tests.conftest import SPANS as SPAN_EXPORTER  # noqa: E402


def create_app() -> FastAPI:
    """A minimal app with just the gateway's own routes — these tests need
    nothing external (no DB/Redis), unlike harness-service's full app.main.create_app()."""
    app = FastAPI()
    app.add_middleware(RequestMiddleware)
    app.include_router(tool_calls.router)
    return app


RUN_TOKEN = "run-token-abc"
RUN_ID = "11111111-1111-1111-1111-111111111111"
AGENT_ID = "22222222-2222-2222-2222-222222222222"
AGENT_VERSION_ID = "33333333-3333-3333-3333-333333333333"
TENANT_ID = 7
INTERNAL_TOKEN = "internal-secret"
RUNNER_URL = "http://python-runner.test"
RUNNER_TOKEN = "runner-token-" + "r" * 32

PUBLIC_IP = "93.184.216.34"
HOSTS = {
    "mcp.tools.test": [PUBLIC_IP],
    "api.tools.test": ["93.184.216.35"],
    "other.tools.test": ["93.184.216.36"],
    "loopback.tools.test": ["127.0.0.1"],
    "metadata.tools.test": ["169.254.169.254"],
    "private.tools.test": ["10.1.2.3"],
    # Resolves to a public address, but nothing listens there.
    "down.tools.test": ["93.184.216.37"],
    # The egress proxy answers CONNECT with an error for this one.
    "proxy-down.tools.test": ["93.184.216.38"],
    "mixed.tools.test": [PUBLIC_IP, "10.9.9.9"],
}


async def fake_resolver(host: str, port: int) -> list[str]:
    try:
        import ipaddress

        ipaddress.ip_address(host)
        return [host]
    except ValueError:
        pass
    if host not in HOSTS:
        raise EgressDenied(f"Cannot resolve host '{host}'")
    return HOSTS[host]


# ── MCP test server ──


@dataclass
class McpServerState:
    sse: bool = False
    server_version: Optional[str] = None
    session_id: Optional[str] = "sess-1"
    pages: list[list[dict]] = field(default_factory=list)
    requests: list[dict] = field(default_factory=list)


def make_mcp_app(state: McpServerState) -> FastAPI:
    app = FastAPI()

    def respond(payload: dict, headers: Optional[dict] = None) -> Response:
        if state.sse:
            note = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"level": "info", "data": "x"}}
            body = f": keepalive\n\nevent: message\ndata: {json.dumps(note)}\n\nevent: message\nid: 1\ndata: {json.dumps(payload)}\n\n"
            return Response(body, media_type="text/event-stream", headers=headers)
        return JSONResponse(payload, headers=headers)

    @app.post("/mcp")
    async def mcp(request: Request):
        message = await request.json()
        state.requests.append({"headers": dict(request.headers), "body": message})
        if "id" not in message:
            return Response(status_code=202)
        method = message["method"]
        if method == "initialize":
            result = {
                "protocolVersion": state.server_version or message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "test", "version": "1"},
            }
            headers = {"Mcp-Session-Id": state.session_id} if state.session_id else None
            return respond({"jsonrpc": "2.0", "id": message["id"], "result": result}, headers)
        if state.session_id and request.headers.get("mcp-session-id") != state.session_id:
            return JSONResponse({"error": "bad session"}, status_code=400)
        if method == "tools/list":
            cursor = (message.get("params") or {}).get("cursor")
            index = int(cursor) if cursor else 0
            result: dict[str, Any] = {"tools": state.pages[index]}
            if index + 1 < len(state.pages):
                result["nextCursor"] = str(index + 1)
            return respond({"jsonrpc": "2.0", "id": message["id"], "result": result})
        if method == "tools/call":
            name = message["params"]["name"]
            args = message["params"]["arguments"]
            if name == "slow":
                await asyncio.sleep(2)
            if name == "huge_error":
                return respond({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32000, "message": "e" * 100_000}})
            if name == "fail":
                result = {"content": [{"type": "text", "text": "boom"}], "isError": True}
            elif name == "big":
                result = {"content": [{"type": "text", "text": "é" * 100}]}
            else:
                result = {
                    "content": [
                        {"type": "text", "text": json.dumps(args, sort_keys=True)},
                        {"type": "image", "data": "AAAA", "mimeType": "image/png"},
                        {"type": "text", "text": "done"},
                    ]
                }
            return respond({"jsonrpc": "2.0", "id": message["id"], "result": result})
        return respond({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": "nope"}})

    return app


# ── OpenAPI test server ──


@dataclass
class ApiServerState:
    requests: list[dict] = field(default_factory=list)


def make_api_app(state: ApiServerState) -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def record(request: Request, call_next):
        body = await request.body()
        state.requests.append(
            {"method": request.method, "path": request.url.path, "query": str(request.url.query),
             "headers": dict(request.headers), "body": body}
        )
        return await call_next(request)

    @app.get("/items/{item_id}")
    async def get_item(item_id: str, q: Optional[str] = None):
        return {"id": item_id, "q": q}

    @app.post("/items")
    async def create_item(request: Request):
        return JSONResponse({"created": await request.json()}, status_code=201)

    @app.get("/fail")
    async def fail():
        return JSONResponse({"detail": "broken"}, status_code=500)

    @app.get("/redirect/metadata")
    async def redirect_metadata():
        return RedirectResponse("https://metadata.tools.test/latest/meta-data", status_code=302)

    @app.get("/redirect/same")
    async def redirect_same():
        return RedirectResponse("/items/42", status_code=302)

    @app.get("/redirect/other")
    async def redirect_other():
        return RedirectResponse("https://other.tools.test/items/9", status_code=307)

    @app.get("/redirect/loop")
    async def redirect_loop():
        return RedirectResponse("/redirect/loop", status_code=302)

    return app


class RoutingTransport(httpx.AsyncBaseTransport):
    """Dispatches by Host header to in-process ASGI apps; records what was connected to."""

    def __init__(self, apps: dict[str, FastAPI], log: list[dict]):
        self._apps = {host: httpx.ASGITransport(app=app) for host, app in apps.items()}
        self._log = log

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.headers["host"].split(":")[0]
        self._log.append(
            {"url": str(request.url), "host": host, "sni": request.extensions.get("sni_hostname"),
             "headers": dict(request.headers)}
        )
        if host == "proxy-down.tools.test":
            raise httpx.ProxyError("502 Bad Gateway", request=request)
        if host not in self._apps:
            raise httpx.ConnectError("Connection refused", request=request)
        return await self._apps[host].handle_async_request(request)


# ── Internal services (auth-service, platform-core) ──


def make_binding(**overrides: Any) -> dict[str, Any]:
    binding = {
        "agent_id": AGENT_ID,
        "agent_status": "active",
        "agent_version_status": "published",
        "tool_id": "55555555-5555-5555-5555-555555555555",
        "tool_status": "published",
        "upstream_name": "echo",
        "input_schema": {
            "type": "object",
            "properties": {"text": {"type": "string"}, "tenant_id": {"type": "integer"}},
            "required": ["text"],
        },
        "output_schema": None,
        "http_binding": None,
        "side_effect": "read",
        "timeout_ms": 5000,
        "max_output_bytes": 32768,
        "server": {
            "id": "66666666-6666-6666-6666-666666666666",
            "status": "active",
            "source_type": "mcp_remote",
            "endpoint_url": "https://mcp.tools.test/mcp",
            "protocol_version": "2025-11-25",
        },
        "credential": None,
    }
    server = overrides.pop("server", None)
    binding.update(overrides)
    if server:
        binding["server"] = {**binding["server"], **server}
    return binding


def openapi_binding(path: str, method: str = "GET", params: Optional[dict] = None, body: bool = False, **kw):
    schema = kw.pop("input_schema", {"type": "object"})
    return make_binding(
        upstream_name="op",
        input_schema=schema,
        http_binding={"method": method, "base_url": "https://api.tools.test", "path": path,
                      "params": params or {}, "body": body},
        server={"source_type": "openapi", "endpoint_url": "https://api.tools.test", "protocol_version": None},
        **kw,
    )


@dataclass
class InternalState:
    bindings: dict[str, Any] = field(default_factory=dict)
    # Bound, but the owner no longer shares the tool (registry 403 TOOL_NOT_SHARED).
    not_shared: set[str] = field(default_factory=set)
    binding_status: int = 200
    auth_status: int = 200
    auth_headers: dict[str, str] = field(
        default_factory=lambda: {
            "X-Auth-Type": "run",
            "X-Tenant-ID": str(TENANT_ID),
            "X-Agent-ID": AGENT_ID,
            "X-Agent-Version-ID": AGENT_VERSION_ID,
            "X-Run-ID": RUN_ID,
        }
    )
    auth_calls: list[httpx.Request] = field(default_factory=list)
    # (tenant_id, agent_version_id, exposed_name) of every registry lookup
    binding_calls: list[tuple[int, str, str]] = field(default_factory=list)


def make_internal_handler(state: InternalState) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/validate":
            state.auth_calls.append(request)
            if state.auth_status != 200:
                return httpx.Response(state.auth_status, json={"detail": {"code": "TOKEN_REVOKED"}})
            return httpx.Response(200, headers=state.auth_headers)
        return httpx.Response(500)

    return handler


def make_binding_lookup(state: InternalState):
    """Stands in for the registry read: the same outcomes resolve_bound_tool gives."""
    from ai4i_core.exceptions import AppError, EntityNotFoundError
    from sqlalchemy.exc import OperationalError

    async def lookup(tenant_id: int, agent_version_id, exposed_name: str):
        state.binding_calls.append((tenant_id, str(agent_version_id), exposed_name))
        if state.binding_status == 403:
            raise AppError("Forbidden.", code="FORBIDDEN", status_code=403)
        if state.binding_status != 200:
            raise OperationalError("SELECT", {}, Exception("database unavailable"))
        if exposed_name in state.not_shared:
            raise AppError("No longer shared.", code="TOOL_NOT_SHARED", status_code=403)
        if tenant_id != TENANT_ID or str(agent_version_id) != AGENT_VERSION_ID or exposed_name not in state.bindings:
            raise EntityNotFoundError(f"Binding {exposed_name}")
        binding = state.bindings[exposed_name]
        return SimpleNamespace(model_dump=lambda mode="python": binding)

    return lookup


class FakeKafkaProducer:
    """kafka-python producer stand-in: records sends, or raises when fail is set."""

    def __init__(self):
        self.sent: list[tuple[str, dict]] = []
        self.fail = False

    def send(self, topic: str, value: dict):
        if self.fail:
            raise RuntimeError("broker unavailable")
        self.sent.append((topic, value))
        return _FakeSendFuture()


class _FakeSendFuture:
    def add_errback(self, fn):
        return self


@dataclass
class Env:
    client: httpx.AsyncClient
    internal: InternalState
    mcp: McpServerState
    api: ApiServerState
    upstream_log: list[dict]
    kafka: FakeKafkaProducer
    state: Any = None

    async def usage_records(self) -> list[dict]:
        await self.state.usage.flush()
        return [value for _, value in self.kafka.sent]

    async def call(self, exposed_name: str, arguments: Optional[dict] = None, **body: Any) -> httpx.Response:
        payload = {"run_id": RUN_ID, "tool_call_id": "call-1", "exposed_name": exposed_name,
                   "arguments": arguments or {}, **body}
        headers = {"Authorization": f"Bearer {RUN_TOKEN}"}
        return await self.client.post("/internal/v1/tool-calls", json=payload, headers=headers)


def gateway_settings(**overrides: Any) -> Settings:
    values = {
        "environment": "test",
        "auth_service_url": "http://auth.internal",
        "internal_service_token": INTERNAL_TOKEN,
        "egress_allow_hosts": "",
        "egress_proxy_url": None,
        # Settings fields these gateway tests never touch, but which have no default.
        "llm_base_url": "http://llm.invalid",
        "python_runner_url": RUNNER_URL,
        "python_runner_token": RUNNER_TOKEN,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def runner_settings(**overrides: Any) -> RunnerSettings:
    values = {"environment": "test", "python_runner_token": RUNNER_TOKEN, "egress_allow_hosts": ""}
    values.update(overrides)
    return RunnerSettings(**values)


@pytest.fixture(autouse=True)
def _reset_spans():
    SPAN_EXPORTER.clear()


@pytest.fixture
def settings_overrides() -> dict:
    return {}


@pytest.fixture
def runner_overrides() -> dict:
    return {}


@pytest.fixture
async def env(settings_overrides, runner_overrides):
    internal = InternalState()
    mcp_state = McpServerState()
    api_state = ApiServerState()
    upstream_log: list[dict] = []
    kafka = FakeKafkaProducer()
    apps = {
        "mcp.tools.test": make_mcp_app(mcp_state),
        "api.tools.test": make_api_app(api_state),
        "other.tools.test": make_api_app(api_state),
        "loopback.tools.test": make_api_app(api_state),
    }
    # The Python tool runner: a separate service in production, its app in-process here,
    # with the same upstreams and resolver as harness's egress.
    runner = create_runner_app(
        runner_settings(**runner_overrides),
        transport_factory=lambda: RoutingTransport(apps, upstream_log),
        resolver=fake_resolver,
    )
    app = create_app()
    app.state.gateway = build_state(
        gateway_settings(**settings_overrides),
        internal_transport=httpx.MockTransport(make_internal_handler(internal)),
        upstream_transport_factory=lambda: RoutingTransport(apps, upstream_log),
        resolver=fake_resolver,
        usage_producer=kafka,
        binding_lookup=make_binding_lookup(internal),
        python_runner_transport=httpx.ASGITransport(app=runner),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gateway") as client:
        yield Env(client, internal, mcp_state, api_state, upstream_log, kafka, app.state.gateway)
    await app.state.gateway.aclose()
    await runner.state.sandbox.aclose()
