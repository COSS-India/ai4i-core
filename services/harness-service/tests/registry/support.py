"""Shared support for the registry DB tests.

Each test runs against the session's throwaway database (tests/conftest.py:
the harness's ai4iplatform_core revisions applied), inside a transaction that
is always rolled back (services' commits become savepoint releases). Tool
discovery and tool calls go through the real gateway (discoverer, executor,
egress policy, output-schema check) to an in-process MCP server; only DNS and
the transport are faked.
"""

import base64
import json
import os
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core import crypto
from app.core.config import Settings
from app.gateway.state import build_state
from app.python_runner.app import create_app as create_runner_app
from app.python_runner.config import RunnerSettings
from app.registry.schemas.agent import AgentCreate, AgentTestBody
from app.registry.schemas.tool import ReviewBody, ToolServerCreate, ToolServerShareKey, ToolTestBody, ToolUpdate
from app.registry.services import agent_service, tool_service
from app.registry.services.listing import list_query
from app.registry.services.scope import CallerScope

TENANT_A, TENANT_B = 990301, 990302
A = CallerScope(tenant_id=TENANT_A, is_admin=False, can_write=True, user_id="user-a")
B = CallerScope(tenant_id=TENANT_B, is_admin=False, can_write=True, user_id="user-b")
ADMIN = CallerScope(tenant_id=TENANT_A, is_admin=True, can_write=True, user_id="admin")
READER_A = CallerScope(tenant_id=TENANT_A, is_admin=False, can_write=False, user_id="reader-a")
KEY_A = "key-of-tenant-a"
KEY_B = "key-of-tenant-b"
MCP_HOST = "mcp.tools.test"
MCP_URL = f"https://{MCP_HOST}/mcp"

SPEC = {
    "instructions": "Answer usage questions.",
    "graph": "react",
    "llm": {"temperature": 0.2, "max_tokens": 2048, "parallel_tool_calls": False},
    "limits": {
        "max_steps": 20, "max_tool_calls": 30, "max_input_tokens": 200000,
        "max_output_tokens": 20000, "max_wall_clock_s": 300, "max_same_call_repeats": 2,
    },
    "output": {"json_schema": None},
}

USAGE_SCHEMA = {
    "type": "object",
    "properties": {"month": {"type": "string"}, "calls": {"type": "integer"}},
    "required": ["month", "calls"],
}


def usage_tool(name: str = "get_usage", **extra) -> dict:
    """An MCP tool definition as tools/list returns it."""
    return {
        "name": name,
        "description": "Usage for a month",
        "inputSchema": {"type": "object", "properties": {"month": {"type": "string"}}, "required": ["month"]},
        "annotations": {"readOnlyHint": True},
        **extra,
    }


# ── in-process MCP server ──


@dataclass
class McpUpstream:
    tools: List[dict] = field(default_factory=lambda: [usage_tool()])
    # tool name -> arguments -> MCP result
    results: Dict[str, Callable[[dict], dict]] = field(default_factory=dict)
    requests: List[dict] = field(default_factory=list)

    def calls(self, method: str) -> List[dict]:
        return [r for r in self.requests if r["body"].get("method") == method]

    def app(self) -> FastAPI:
        app = FastAPI()

        @app.post("/mcp")
        async def mcp(request: Request):
            message = await request.json()
            self.requests.append({"headers": dict(request.headers), "body": message})
            if "id" not in message:
                return Response(status_code=202)
            method = message["method"]
            if method == "initialize":
                result = {
                    "protocolVersion": message["params"]["protocolVersion"],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "test", "version": "1"},
                }
            elif method == "tools/list":
                result = {"tools": self.tools}
            elif method == "tools/call":
                name, args = message["params"]["name"], message["params"]["arguments"]
                handler = self.results.get(name)
                if handler is None:
                    data = {"month": args.get("month", ""), "calls": 42}
                    result = {"content": [{"type": "text", "text": json.dumps(data)}], "structuredContent": data}
                else:
                    result = handler(args)
            else:
                return JSONResponse({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": "no"}})
            return JSONResponse({"jsonrpc": "2.0", "id": message["id"], "result": result})

        return app


class _Transport(httpx.AsyncBaseTransport):
    def __init__(self, app: FastAPI):
        self._app = httpx.ASGITransport(app=app)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._app.handle_async_request(request)


async def _resolver(host: str, port: int) -> list:
    return ["93.184.216.34"]


@dataclass
class Gateway:
    upstream: McpUpstream
    discoverer: Any
    executor: Any


RUNNER_TOKEN = "runner-token-" + "r" * 32


@pytest_asyncio.fixture()
async def gateway():
    upstream = McpUpstream()
    # The Python tool runner (custom_python tools), in-process with the same upstream.
    runner = create_runner_app(
        RunnerSettings(environment="test", python_runner_token=RUNNER_TOKEN, egress_allow_hosts="", egress_proxy_url=None),
        transport_factory=lambda: _Transport(upstream.app()),
        resolver=_resolver,
    )
    state = build_state(
        Settings(
            _env_file=None, environment="test", llm_base_url="http://llm.invalid", egress_allow_hosts="",
            egress_proxy_url=None, python_runner_url="http://python-runner.test", python_runner_token=RUNNER_TOKEN,
        ),
        internal_transport=httpx.MockTransport(lambda request: httpx.Response(500)),
        upstream_transport_factory=lambda: _Transport(upstream.app()),
        resolver=_resolver,
        usage_producer=object(),
        python_runner_transport=httpx.ASGITransport(app=runner),
    )
    yield Gateway(upstream, state.discoverer, state.executor)
    await state.python_runner.aclose()
    await runner.state.sandbox.aclose()


@pytest.fixture(autouse=True)
def _crypto_key():
    crypto.configure_key(base64.b64encode(os.urandom(32)).decode())
    yield
    crypto.configure_key(None)


@pytest_asyncio.fixture()
async def session(test_database):
    url, reason = test_database
    if url is None:
        pytest.skip(f"DB-backed test skipped: {reason}")
    engine = create_async_engine(url)
    conn = await engine.connect()
    trans = await conn.begin()
    try:
        yield AsyncSession(bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False)
    finally:
        await trans.rollback()
        await conn.close()
        await engine.dispose()


async def in_savepoint(session, statement, params):
    """Run one statement in its own savepoint, so a failure doesn't end the test's transaction."""
    async with session.begin_nested():
        await session.execute(statement, params)


async def listed(list_fn, owner="all"):
    return (await list_fn(list_query(owner))).items


# ── model management rows ──


async def model_service(
    session, *, published: bool = True, supports_tools: bool = True, parallel: bool = False
) -> str:
    """A model service as model management stores it (mm_services → mm_models)."""
    model_id = f"model-{uuid.uuid4().hex[:8]}"
    service_id = f"svc-{uuid.uuid4().hex[:8]}"
    await session.execute(
        text(
            "INSERT INTO mm_models (model_id, version, supports_tools, supports_parallel_tool_calls) "
            "VALUES (:m, '1', :t, :p)"
        ),
        {"m": model_id, "t": supports_tools, "p": parallel},
    )
    await session.execute(
        text(
            "INSERT INTO mm_services (service_id, model_id, model_version, is_published) VALUES (:s, :m, '1', :pub)"
        ),
        {"s": service_id, "m": model_id, "pub": published},
    )
    return service_id


# ── registry flows ──


def server_body(name: Optional[str] = None, *, api_key: Optional[str] = KEY_A, **extra) -> ToolServerCreate:
    values = {
        "name": name or f"in.acme.t{uuid.uuid4().hex[:8]}",
        "source_type": "mcp_remote",
        "endpoint_url": MCP_URL,
        **extra,
    }
    if api_key is not None:
        values.setdefault("auth_header", "X-Api-Key")
        values["api_key"] = api_key
    return ToolServerCreate.model_validate(values)


async def register(session, gw: Gateway, scope=A, share_key: bool = False, **kwargs):
    server = await tool_service.create_server(session, scope, server_body(**kwargs), gw.discoverer)
    if share_key:
        await tool_service.set_server_share_key(session, scope, server.id, ToolServerShareKey(share_key=True))
        server = await tool_service.get_server(session, scope, server.id)
    return server


async def publish_tool(session, gw: Gateway, tool_id, scope=A, arguments=None, schema=USAGE_SCHEMA):
    """Output schema, a passing test and an approving review: the tool is published."""
    await tool_service.update_tool(session, scope, tool_id, ToolUpdate(output_schema=schema))
    test = await tool_service.test_tool(
        session, scope, tool_id, ToolTestBody(arguments=arguments or {"month": "2026-12"}), gw.executor
    )
    assert test.passed, test
    return await tool_service.review_tool(session, scope, tool_id, ReviewBody(decision="approve"))


async def published_server(session, gw: Gateway, scope=A, **kwargs):
    server = await register(session, gw, scope, **kwargs)
    tool = await publish_tool(session, gw, server.tools[0].id, scope)
    return server, tool


def agent_body(service_id: str, tools: List[tuple] = (), name: str = "usage-helper", skills=(), visibility="public"):
    """``tools``: (tool_id, exposed_name) pairs."""
    return AgentCreate.model_validate(
        {
            "name": name,
            "model_service_id": service_id,
            "spec": SPEC,
            "bindings": [{"tool_id": str(t), "exposed_name": n} for t, n in tools],
            "skills": list(skills),
            "visibility": visibility,
        }
    )


async def publish_agent(session, gw: Gateway, agent_id, version: int = 1, scope=A, arguments=None):
    """Test the version and approve it."""
    test = await agent_service.test_agent_version(
        session, scope, agent_id, version, AgentTestBody(arguments=arguments or {}), gw.executor
    )
    assert test.passed, test
    return await agent_service.review_agent_version(session, scope, agent_id, version, ReviewBody(decision="approve"))
