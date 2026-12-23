"""Agent runtime service — FastAPI application factory."""

import asyncio
import logging
from contextlib import asynccontextmanager

import httpx
from ai4i_core.bootstrap.database import close_database, get_engine, init_database
from ai4i_core.bootstrap.redis import close_redis, get_redis_client, init_redis
from ai4i_core.exceptions import register_exception_handlers
from ai4i_core.kafka import close_kafka_producer, init_kafka_producer
from ai4i_core.logging import RequestMiddleware, configure_logging
from fastapi import FastAPI
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.clients import Clients
from app.core import crypto
from app.core.body_limit import BodySizeLimitMiddleware
from app.core.config import Settings, settings
from app.core.tracing import setup_tracing, shutdown_tracing
from app.dependencies import Runtime
from app.gateway.routes import tool_calls as gateway_tool_calls
from app.gateway.state import build_state
from app.models import SCHEMA
from app.registry.database import session_factory as registry_session_factory
from app.registry.services import drift_check
from app.repositories.runs import RunStore
from app.routes import api_router, health
from app.runtime.executor import RunExecutor
from app.runtime.worker import RunWorker

logger = logging.getLogger(__name__)


def check_egress_settings(cfg: Settings) -> None:
    """Refuse to start a non-local environment whose tool egress has no second barrier.

    Without EGRESS_PROXY_URL the in-process check is the only guard, and it allows
    cluster addresses that sit in public IP space unless EGRESS_DENY_CIDRS lists them.
    EGRESS_ALLOW_HOSTS (hosts that skip the IP check) is for local testing only.
    """
    if cfg.is_local_environment:
        if cfg.egress_allow_hosts:
            logger.warning("EGRESS_ALLOW_HOSTS is set; the tool egress IP check is bypassed for those hosts")
        return
    if cfg.egress_allow_hosts:
        raise RuntimeError(f"EGRESS_ALLOW_HOSTS must be empty when ENVIRONMENT={cfg.environment!r}")
    if cfg.egress_proxy_url:
        return
    if cfg.requires_egress_proxy:
        raise RuntimeError(f"EGRESS_PROXY_URL is required when ENVIRONMENT={cfg.environment!r}")
    if not cfg.egress_deny_cidr_list:
        raise RuntimeError(
            f"EGRESS_DENY_CIDRS is required when EGRESS_PROXY_REQUIRED=false and ENVIRONMENT={cfg.environment!r}"
        )
    logger.warning(
        "EGRESS_PROXY_REQUIRED is false and EGRESS_PROXY_URL is unset: tool traffic is guarded only by "
        "the in-process egress check and EGRESS_DENY_CIDRS"
    )


def checkpoint_pool(cfg: Settings) -> AsyncConnectionPool:
    return AsyncConnectionPool(
        conninfo=cfg.get_checkpoint_conninfo(),
        max_size=cfg.checkpoint_pool_size,
        open=False,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": f"-c search_path={SCHEMA}",
        },
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg: Settings = app.state.settings
    check_egress_settings(cfg)
    setup_tracing(cfg)
    init_kafka_producer(cfg.kafka_server, cfg.kafka_topic_otel_trace, enabled=cfg.kafka_enabled)
    if not cfg.kafka_enabled:
        logger.warning("KAFKA_ENABLED is false: tool calls are not metered")
    crypto.configure_key(cfg.service_credentials_encryption_key)
    crypto.validate_key()
    app.state.gateway = build_state(cfg)

    await init_database(cfg.get_database_url(), pool_size=cfg.db_pool_size, max_overflow=cfg.db_max_overflow)
    await init_redis(cfg.get_redis_url(), socket_timeout=cfg.redis_timeout)
    redis = get_redis_client()
    http = httpx.AsyncClient(timeout=cfg.http_timeout_s)
    app.state.http_client = http
    pool = checkpoint_pool(cfg)
    await pool.open()
    checkpointer = AsyncPostgresSaver(pool)
    await checkpointer.setup()

    store = RunStore(get_engine(), redis)
    clients = Clients(http, cfg, app.state.gateway)
    app.state.runtime = Runtime(settings=cfg, store=store, clients=clients, redis=redis, checkpointer=checkpointer)
    worker = RunWorker(cfg, redis, store, RunExecutor(cfg, store, clients, redis, checkpointer))
    app.state.worker = worker
    await worker.start()
    drift_task = asyncio.create_task(
        drift_check.run_forever(
            registry_session_factory(),
            redis,
            app.state.gateway.discoverer,
        )
    )
    logger.info("%s v%s started", cfg.service_name, cfg.service_version)
    try:
        yield
    finally:
        drift_task.cancel()
        await asyncio.gather(drift_task, return_exceptions=True)
        await worker.stop()
        await pool.close()
        await http.aclose()
        await close_redis()
        await close_database()
        await app.state.gateway.aclose()
        close_kafka_producer()
        shutdown_tracing()


def create_app(cfg: Settings = settings) -> FastAPI:
    configure_logging(service_name=cfg.service_name, log_level=cfg.log_level)
    app = FastAPI(
        title="Harness Service",
        version=cfg.service_version,
        description="Runs, threads and step streams for AI Switch agents.",
        lifespan=lifespan,
    )
    app.state.settings = cfg
    register_exception_handlers(app)
    app.add_middleware(RequestMiddleware)
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=cfg.max_request_bytes)
    app.include_router(health.router)
    app.include_router(api_router)
    app.include_router(gateway_tool_calls.router)
    return app


app = create_app()
