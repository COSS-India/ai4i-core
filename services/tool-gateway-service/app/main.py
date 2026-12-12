"""Tool gateway service — FastAPI application factory."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from ai4i_core.kafka import close_kafka_producer, init_kafka_producer
from ai4i_core.logging import RequestMiddleware, configure_logging
from app.core.config import settings
from app.core.tracing import setup_tracing, shutdown_tracing
from app.routes import discover, tool_calls
from app.state import build_state

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting %s v%s", settings.service_name, settings.service_version)
    if not settings.internal_service_token:
        logger.warning("INTERNAL_SERVICE_TOKEN is not set: discover is disabled and binding lookups will be rejected")
    if settings.egress_allow_hosts:
        logger.warning("EGRESS_ALLOW_HOSTS is set; the egress IP check is bypassed for those hosts")
    setup_tracing()
    init_kafka_producer(settings.kafka_server, settings.kafka_topic_otel_trace, enabled=settings.kafka_enabled)
    if not settings.kafka_enabled:
        logger.warning("KAFKA_ENABLED is false: tool calls are not metered")
    app.state.gateway = build_state(settings)
    yield
    await app.state.gateway.aclose()
    close_kafka_producer()
    shutdown_tracing()
    logger.info("Shutdown complete.")


def create_app() -> FastAPI:
    configure_logging(service_name=settings.service_name, log_level=settings.log_level)
    app = FastAPI(
        title="Tool Gateway Service",
        version=settings.service_version,
        description="Executes agent tool calls against registered MCP and OpenAPI upstreams.",
        lifespan=lifespan,
    )
    app.add_middleware(RequestMiddleware)
    app.include_router(tool_calls.router)
    app.include_router(discover.router)

    @app.get("/health", include_in_schema=False)
    async def health():
        return {"status": "healthy"}

    return app


app = create_app()
