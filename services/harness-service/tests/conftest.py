"""Test configuration.

Unit tests need nothing external. DB-backed tests (marker ``db``) need the
local Postgres and Redis from this service's .env; each test session creates
a throwaway database, applies the ai4iplatform_core revisions the harness
owns (MIGRATIONS, in order: agent_runtime and the registry) on top of a stub
of the two model-management tables the registry reads, and drops it at the
end. Upstream HTTP services are respx routers mounted as the httpx transport.
"""

import asyncio
import base64
import importlib.util
import json
import os
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import pytest

SERVICE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVICE_ROOT.parents[1]
_VERSIONS = REPO_ROOT / "infrastructure/databases/migrations/postgres/alembic/versions/ai4iplatform_core"
# model management's tables, as far as the registry migrations and reads need them.
MODEL_MANAGEMENT_STUB = """
CREATE TABLE mm_models (
    id SERIAL PRIMARY KEY, model_id VARCHAR(255) NOT NULL, version VARCHAR(100) NOT NULL
);
CREATE TABLE mm_services (
    id SERIAL PRIMARY KEY, service_id VARCHAR(255) NOT NULL UNIQUE, model_id VARCHAR(255) NOT NULL,
    model_version VARCHAR(100) NOT NULL, is_published BOOLEAN NOT NULL DEFAULT false,
    deleted_at TIMESTAMPTZ
);
"""
MIGRATIONS = (
    _VERSIONS / "b8f2d1e3c4a5_create_agent_runtime_schema.py",
    _VERSIONS / "54d7fcf3a374_add_runs_tenant_agent_created_index.py",
    MODEL_MANAGEMENT_STUB,
    _VERSIONS / "a9e1c0d2b3f4_add_agent_registry_tables.py",
    _VERSIONS / "d7a3c9e5b1f8_add_skills_tables.py",
    _VERSIONS / "f3b8a1c6d2e7_add_registry_visibility.py",
    _VERSIONS / "daa7fb3057c7_registry_review_flow.py",
    _VERSIONS / "008d815b36c9_registry_tests_keep_verdict_only.py",
    _VERSIONS / "80e52382ec8c_tool_servers_share_key.py",
    _VERSIONS / "cd32564e1034_tool_versions.py",
    _VERSIONS / "8d61e2530c8c_tools_removed_at.py",
    _VERSIONS / "b82434c5a8f1_tools_carry_their_definition.py",
    _VERSIONS / "df03c7c7c3e9_tool_source_type_custom_python.py",
)
sys.path.insert(0, str(SERVICE_ROOT))
os.chdir(SERVICE_ROOT)
os.environ.setdefault("INTERNAL_SERVICE_TOKEN", "test-internal-token")
os.environ.setdefault("LLM_BASE_URL", "http://gateway.test/api/v1")
os.environ.setdefault("ENVIRONMENT", "test")

import httpx  # noqa: E402
import pytest_asyncio  # noqa: E402
import respx  # noqa: E402

from opentelemetry import trace  # noqa: E402
from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402

from app.core.config import Settings  # noqa: E402

SPANS = InMemorySpanExporter()
_provider = TracerProvider()
_provider.add_span_processor(SimpleSpanProcessor(SPANS))
trace.set_tracer_provider(_provider)

INTERNAL_TOKEN = "test-internal-token"
AUTH = "http://auth.test"
CREDENTIALS_KEY = base64.b64encode(os.urandom(32)).decode()
LLM = "http://llm.test/api/v1"


def base_settings(**overrides) -> Settings:
    values = dict(
        environment="test",
        internal_service_token=INTERNAL_TOKEN,
        auth_service_url=AUTH,
        llm_base_url=LLM,
        service_credentials_encryption_key=CREDENTIALS_KEY,
    )
    values.update(overrides)
    return Settings(**values)


# ── throwaway database ───────────────────────────────────────────────────────


def run_revisions(sync_conn, revisions=MIGRATIONS, downgrade: bool = False) -> None:
    """Apply ``revisions`` in order (or run their downgrades). One transaction
    per revision, owned by alembic, as `alembic upgrade` runs them (a revision
    may commit part of its work in an autocommit block)."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from sqlalchemy import text

    ctx = MigrationContext.configure(sync_conn)
    for path in revisions:
        with ctx.begin_transaction():
            if isinstance(path, str):
                for statement in filter(str.strip, path.split(";")):
                    sync_conn.execute(text(statement))
                continue
            spec = importlib.util.spec_from_file_location(f"core_migration_{path.stem}", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            with Operations.context(ctx):
                module.downgrade() if downgrade else module.upgrade()


async def _create_test_db(cfg: Settings, name: str, revisions=MIGRATIONS) -> Optional[str]:
    import asyncpg
    from sqlalchemy.ext.asyncio import create_async_engine

    try:
        admin = await asyncpg.connect(
            user=cfg.postgres_user, password=cfg.postgres_password, host=cfg.postgres_host,
            port=cfg.postgres_port, database="postgres", timeout=3,
        )
    except Exception as exc:  # noqa: BLE001
        return f"Postgres not reachable at {cfg.postgres_host}:{cfg.postgres_port} ({type(exc).__name__})"
    try:
        await admin.execute(f'CREATE DATABASE "{name}"')
    finally:
        await admin.close()
    url = cfg.get_database_url().rsplit("/", 1)[0] + f"/{name}"
    engine = create_async_engine(url)
    async with engine.connect() as conn:
        await conn.run_sync(run_revisions, revisions)
    await engine.dispose()
    return None


async def _drop_test_db(cfg: Settings, name: str) -> None:
    import asyncpg

    admin = await asyncpg.connect(
        user=cfg.postgres_user, password=cfg.postgres_password, host=cfg.postgres_host,
        port=cfg.postgres_port, database="postgres",
    )
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    finally:
        await admin.close()


async def _redis_ok(cfg: Settings) -> Optional[str]:
    import redis.asyncio as aioredis

    client = aioredis.from_url(cfg.get_redis_url(), socket_connect_timeout=3)
    try:
        await client.ping()
        return None
    except Exception as exc:  # noqa: BLE001
        return f"Redis not reachable at {cfg.redis_host}:{cfg.redis_port} ({type(exc).__name__})"
    finally:
        await client.aclose()


@pytest.fixture(scope="session")
def test_database():
    cfg = base_settings()
    name = f"agent_runtime_test_{uuid.uuid4().hex[:10]}"
    reason = asyncio.run(_redis_ok(cfg))
    if reason is None:
        reason = asyncio.run(_create_test_db(cfg, name))
    if reason is not None:
        yield None, reason
        return
    yield cfg.get_database_url().rsplit("/", 1)[0] + f"/{name}", None
    asyncio.run(_drop_test_db(cfg, name))


# ── fake upstreams ──────────────────────────────────────────────────────────


def orig(call_id: str) -> str:
    """The model's own tool call id, without the runtime's step prefix."""
    return call_id.split("_", 1)[1]


def tool_call(call_id: str, name: str, args: dict) -> dict:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def llm_reply(content: str = "", calls: Optional[list] = None, prompt: int = 10, completion: int = 5) -> dict:
    message: dict = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = calls
    return {
        "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if calls else "stop"}],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
    }


@dataclass
class Upstreams:
    agents: dict = field(default_factory=dict)
    llm_script: list = field(default_factory=list)
    llm_requests: list = field(default_factory=list)
    tool_handlers: dict = field(default_factory=dict)
    tool_requests: list = field(default_factory=list)
    minted: list = field(default_factory=list)
    mint_status: int = 200
    revoked: list = field(default_factory=list)
    resolve_calls: int = 0
    auth_unavailable_calls: int = 0  # next N token validations raise AuthUnavailable
    validate_calls: int = 0
    tool_concurrency: int = 0
    tool_max_concurrency: int = 0

    def add_agent(self, *, tenant_id: int = 1, tools: Optional[list] = None, limits: Optional[dict] = None,
                  llm: Optional[dict] = None, output_schema: Optional[dict] = None,
                  supports_parallel: bool = True, status: str = "active", skills: Optional[list] = None,
                  unavailable_tools: Optional[list] = None) -> dict:
        agent_id = str(uuid.uuid4())
        spec = {
            "instructions": "You are a test agent.",
            "graph": "react",
            "llm": llm or {"temperature": 0.2, "max_tokens": 256, "parallel_tool_calls": True},
            "limits": {
                "max_steps": 10, "max_tool_calls": 10, "max_input_tokens": 100000,
                "max_output_tokens": 10000, "max_wall_clock_s": 60, "max_same_call_repeats": 2,
                **(limits or {}),
            },
            "output": {"json_schema": output_schema},
        }
        agent = {
            "agent_id": agent_id, "tenant_id": tenant_id, "name": f"agent-{agent_id[:6]}", "status": status,
            "agent_version_id": str(uuid.uuid4()), "version": 1, "spec": spec, "spec_hash": "0" * 64,
            "model_service_id": "test-model", "supports_parallel_tool_calls": supports_parallel,
            "tools": tools if tools is not None else [
                {"exposed_name": "lookup", "description": "Look something up.",
                 "input_schema": {"type": "object", "properties": {"q": {"type": "string"}}},
                 "side_effect": "read"},
                {"exposed_name": "create_ticket", "description": "Create a ticket.",
                 "input_schema": {"type": "object", "properties": {"title": {"type": "string"}}},
                 "side_effect": "write"},
            ],
            "skills": skills or [],
            "unavailable_tools": unavailable_tools or [],
        }
        self.agents[agent_id] = agent
        return agent

    async def resolve_agent(self, agent_id: str, tenant_id: int, version: Optional[int]):
        """Stands in for Clients.resolve_agent (the in-process registry read)."""
        from app.clients import ResolvedAgent

        self.resolve_calls += 1
        agent = self.agents.get(agent_id)
        if agent is None or agent["tenant_id"] != tenant_id:
            return None
        return ResolvedAgent.from_json(agent)

    def router(self) -> respx.MockRouter:
        router = respx.MockRouter(assert_all_called=False, assert_all_mocked=True)

        def mint(request: httpx.Request):
            assert request.headers["X-Internal-Service-Token"] == INTERNAL_TOKEN
            body = json.loads(request.content)
            self.minted.append(body)
            if self.mint_status != 200:
                return httpx.Response(self.mint_status, json={"detail": "RUN_USER_SESSION_REVOKED"})
            return httpx.Response(200, json={"token": f"run-token-{body['run_id']}", "expires_at": "2099-01-01T00:00:00Z"})

        def revoke(request: httpx.Request, run_id: str):
            self.revoked.append(run_id)
            return httpx.Response(200, json={"revoked": True})

        def chat(request: httpx.Request):
            self.llm_requests.append({"headers": dict(request.headers), "body": json.loads(request.content)})
            if not self.llm_script:
                return httpx.Response(200, json=llm_reply("done"))
            step = self.llm_script.pop(0)
            if isinstance(step, httpx.Response):
                return step
            return httpx.Response(200, json=step)

        router.post(f"{AUTH}/internal/run-tokens").mock(side_effect=mint)
        router.post(url__regex=rf"^{AUTH}/internal/runs/(?P<run_id>[^/]+)/revoke$").mock(side_effect=revoke)
        router.post(f"{LLM}/chat/completions").mock(side_effect=chat)
        return router

    async def run_tool_call(self, body: dict) -> dict:
        """The in-process gateway's executor delegates to this (see _FakeExecutor
        below) instead of an HTTP call — same handler dispatch as before. A handler
        returning an httpx.Response simulates what used to be the gateway's own
        HTTP status: 503 -> RegistryUnavailable, 401/403/429 -> ToolCallRejected
        (both exceptions app/clients.py's call_tool already knows how to handle)."""
        self.tool_requests.append({"headers": {}, "body": body})
        handler: Callable[[dict], Any] = self.tool_handlers.get(
            body["exposed_name"], lambda b: {"status": "ok", "content": f"result of {b['exposed_name']}"}
        )
        self.tool_concurrency += 1
        self.tool_max_concurrency = max(self.tool_max_concurrency, self.tool_concurrency)
        try:
            result = handler(body)
            if asyncio.iscoroutine(result):
                result = await result
        finally:
            self.tool_concurrency -= 1
        if isinstance(result, httpx.Response):
            if result.status_code == 503:
                from app.gateway.services.registry_client import RegistryUnavailable

                raise RegistryUnavailable()
            if result.status_code in (401, 403, 429):
                from app.gateway.routes.tool_calls import ToolCallRejected

                raise ToolCallRejected(result.status_code, result.content, "application/json")
            result = result.json()
        return {"truncated": False, "error_code": None, "latency_ms": 3, **result}


@dataclass
class _FakeToolResult:
    response: Any
    tool_id: Optional[str] = None


class _FakeValidator:
    """Stands in for RunTokenValidator: recovers the identity minted for this
    token (see Upstreams.router()'s ``mint``) instead of calling auth-service."""

    def __init__(self, up: Upstreams):
        self._up = up

    async def validate(self, token: str):
        from app.gateway.services.auth_client import AuthRejected, AuthUnavailable, RunIdentity

        self._up.validate_calls += 1
        if self._up.auth_unavailable_calls > 0:
            self._up.auth_unavailable_calls -= 1
            raise AuthUnavailable()
        run_id = token.removeprefix("run-token-")
        minted = next((m for m in self._up.minted if m["run_id"] == run_id), None)
        if minted is None:
            raise AuthRejected(403, b'{"detail":"unknown run token"}', "application/json")
        return RunIdentity(
            tenant_id=int(minted["tenant_id"]),
            agent_id=minted["agent_id"],
            agent_version_id=minted["agent_version_id"],
            run_id=run_id,
            application_id=minted.get("application_id"),
            api_key_id=minted.get("api_key_id"),
            tier_id=minted.get("tier_id"),
            user_id=minted.get("user_id"),
        )


class _FakeExecutor:
    """Stands in for ToolExecutor: calls Upstreams.run_tool_call directly
    instead of resolving a binding and making an egress call."""

    def __init__(self, up: Upstreams):
        self._up = up

    async def execute(self, identity, body) -> _FakeToolResult:
        from app.gateway.schemas import ToolCallResponse

        data = await self._up.run_tool_call(
            {"run_id": body.run_id, "tool_call_id": body.tool_call_id,
             "exposed_name": body.exposed_name, "arguments": body.arguments}
        )
        response = ToolCallResponse(
            status=data.get("status") or "error",
            content=data.get("content") if isinstance(data.get("content"), str) else str(data.get("content") or ""),
            truncated=bool(data.get("truncated")),
            error_code=data.get("error_code"),
            latency_ms=int(data.get("latency_ms") or 0),
        )
        return _FakeToolResult(response=response)


def fake_gateway_state(cfg: Settings, up: Upstreams, http: httpx.AsyncClient):
    from app.gateway.services.usage import UsageEmitter
    from app.gateway.state import GatewayState

    return GatewayState(
        settings=cfg,
        internal_client=http,
        validator=_FakeValidator(up),
        executor=_FakeExecutor(up),
        discoverer=None,
        usage=UsageEmitter(None, cfg.kafka_topic_otel_trace),
    )


# ── DB-backed runtime ───────────────────────────────────────────────────────


@dataclass
class Harness:
    settings: Settings
    up: Upstreams
    store: Any
    executor: Any
    worker: Any
    redis: Any
    checkpointer: Any
    api: httpx.AsyncClient
    engine: Any

    def headers(self, tenant_id: int = 1, **extra) -> dict:
        h = {"X-Tenant-ID": str(tenant_id), "X-User-ID": str(uuid.UUID(int=tenant_id)),
             "X-Application-ID": "7", "X-API-Key-ID": "12", "X-Tier-ID": "gold"}
        h.update(extra)
        return h

    async def start_run(self, agent: dict, text: str = "hello", tenant_id: int = 1, **body) -> dict:
        payload = {"agent_id": agent["agent_id"], "input": {"messages": [{"role": "user", "content": text}]}, **body}
        response = await self.api.post("/api/v1/runs", json=payload, headers=self.headers(tenant_id))
        assert response.status_code == 202, response.text
        return response.json()

    async def run_to_end(self, run_id) -> Any:
        await self.executor.process(uuid.UUID(str(run_id)))
        return await self.store.get_run(uuid.UUID(str(run_id)))

    async def wait_terminal(self, run_id, timeout: float = 15.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            row = await self.store.get_run(uuid.UUID(str(run_id)))
            if row.status not in ("queued", "running"):
                return row
            await asyncio.sleep(0.05)
        raise AssertionError(f"run {run_id} did not finish: {row.status}")

    async def events(self, run_id) -> list:
        return list(await self.store.list_events(uuid.UUID(str(run_id)), 0))

    async def steps(self, run_id) -> list:
        from sqlalchemy import select

        from app.models import run_steps

        async with self.engine.connect() as conn:
            return (await conn.execute(
                select(run_steps).where(run_steps.c.run_id == uuid.UUID(str(run_id))).order_by(run_steps.c.seq)
            )).all()


@pytest_asyncio.fixture
async def harness(test_database):
    url, reason = test_database
    if url is None:
        pytest.skip(f"DB-backed test skipped: {reason}")

    import redis.asyncio as aioredis
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.clients import Clients
    from app.dependencies import Runtime
    from app.main import checkpoint_pool, create_app
    from app.repositories.runs import RunStore
    from app.runtime.executor import RunExecutor
    from app.runtime.worker import RunWorker

    cfg = base_settings(
        database_url=url,
        run_stream=f"agent-runs-test-{uuid.uuid4().hex[:8]}",
        heartbeat_interval_s=0.2,
        sse_wait_s=0.05,
        worker_concurrency=4,
    )
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.execute(text(
            "TRUNCATE agent_runtime.run_events, agent_runtime.run_steps, agent_runtime.runs, "
            "agent_runtime.threads CASCADE"
        ))
    redis = aioredis.from_url(cfg.get_redis_url(), decode_responses=True)
    pool = checkpoint_pool(cfg)
    await pool.open()
    checkpointer = AsyncPostgresSaver(pool)
    await checkpointer.setup()

    up = Upstreams()
    http = httpx.AsyncClient(transport=httpx.MockTransport(up.router().async_handler))
    gateway = fake_gateway_state(cfg, up, http)
    store = RunStore(engine, redis)
    clients = Clients(http, cfg, gateway)
    clients.resolve_agent = up.resolve_agent
    executor = RunExecutor(cfg, store, clients, redis, checkpointer)
    worker = RunWorker(cfg, redis, store, executor)
    await worker.ensure_group()

    app = create_app(cfg)
    app.state.gateway = gateway
    app.state.runtime = Runtime(settings=cfg, store=store, clients=clients, redis=redis, checkpointer=checkpointer)
    api = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://runtime.test")
    h = Harness(cfg, up, store, executor, worker, redis, checkpointer, api, engine)
    try:
        yield h
    finally:
        await worker.stop()
        await api.aclose()
        await http.aclose()
        await redis.delete(cfg.run_stream)
        await redis.aclose()
        await pool.close()
        await engine.dispose()
