"""
Main FastAPI application factory for inference service.
Creates and configures the unified inference service with all components.
"""

import asyncio
from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from ai4i_core.observability import setup_observability
from ai4i_core.logging import RequestMiddleware
from routes import router
from config import settings
from trace.setup import setup_tracing

logger = logging.getLogger(__name__)

_PUBLIC_PATHS = {"/", "/health", "/api/v1/inference/health", "/docs", "/redoc", "/openapi.json"}


def _validate_internal_service_token() -> None:
    """Fail fast if service resolution would 403 on every request.

    Every service lookup (Triton and LLM alike) goes through the
    shared-secret-gated GET /internal/services/{id} on platform-core-service.
    An unset token sends an empty X-Internal-Service-Token, which
    platform-core-service's _require_internal_caller always rejects with
    403 — turned into a ConnectionError on every inference call, not just
    LLM ones. Mirrors platform-core-service's app/main.py encryption-key
    check: fail at startup, not on the first request.
    """
    token = settings.MODEL_MANAGEMENT_SERVICE_INTERNAL_TOKEN
    if settings.MODEL_MANAGEMENT_SERVICE_URL and not (token and token.strip()):
        raise RuntimeError(
            "MODEL_MANAGEMENT_SERVICE_INTERNAL_TOKEN is not set. It must match "
            "platform-core-service's INTERNAL_SERVICE_SHARED_SECRET, or every "
            "service resolution call will be rejected with 403."
        )


async def _configure_inference_type_catalogue() -> None:
    """Point ai4i_core.ppu at the catalogue and warm it.

    Redis first — platform-core writes core:inference_type:* and this service
    only reads it — with platform-core's HTTP endpoint as the fallback, since
    MODEL_MANAGEMENT_SERVICE_URL already points there and GET /inference-types
    needs no auth.

    Entirely best-effort. This service is stateless and must start whether or
    not Redis is up; a cold catalogue makes get_unit_type return "unknown",
    which zeroes a span's billed counts exactly as an unmapped task type
    always has, and never fails an inference request.
    """
    from ai4i_core.ppu import configure_catalogue, get_catalogue

    def _redis_factory():
        try:
            import redis.asyncio as aioredis

            return aioredis.Redis(
                host=settings.REDIS_HOST,
                port=settings.REDIS_PORT,
                password=settings.REDIS_PASSWORD,
                db=settings.REDIS_DB,
                socket_timeout=settings.REDIS_TIMEOUT,
                decode_responses=True,
            )
        except Exception as exc:
            logger.warning("Redis unavailable for the inference-type catalogue: %s", type(exc).__name__)
            return None

    configure_catalogue(
        redis_factory=_redis_factory,
        http_base_url=settings.MODEL_MANAGEMENT_SERVICE_URL,
        http_timeout=settings.MODEL_MANAGEMENT_SERVICE_TIMEOUT,
        ttl_seconds=settings.CACHE_TTL_SECONDS,
    )
    try:
        types = await get_catalogue().refresh()
        logger.info("Inference type catalogue warmed: %d types.", len(types))
    except Exception as exc:
        logger.warning("Inference type catalogue warm-up skipped: %s", type(exc).__name__)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Startup/shutdown lifecycle: warm the inference-type catalogue and
    start the background-response billing worker, then flush tracing spans
    on graceful shutdown."""
    _validate_internal_service_token()
    await _configure_inference_type_catalogue()
    from services import background_billing
    billing = asyncio.create_task(background_billing.run_forever()) if settings.RESPONSES_BILLING_POLL_SECONDS else None
    logger.info("✓ Inference service started")
    yield
    if billing is not None:
        billing.cancel()
    from opentelemetry import trace
    provider = trace.get_tracer_provider()
    if hasattr(provider, "shutdown"):
        provider.shutdown()  # flushes the Kafka span exporter
    from services.base.task_service import close_triton_client
    await close_triton_client()
    logger.info("✓ Inference service shutting down")


def _setup_middleware(app: FastAPI) -> None:
    """Configure observability, request-context, and CORS middleware."""
    # Observability — Prometheus /metrics + per-request middleware.
    # Reads OBSERVE_UTIL_* env vars (enabled, debug, metrics_path).
    setup_observability(app)

    # Request context middleware — seeds trace_id and tenant_id (from the
    # gateway-injected X-Tenant-Id) into contextvars BEFORE handlers run, so
    # inference spans carry attributes.tenantId (read via get_context_attributes).
    app.add_middleware(RequestMiddleware)

    # CORS middleware — added last so it is outermost and applies headers
    # even when inner middleware short-circuits the request.
    # allow_credentials is enabled only for an explicit origin list: a
    # wildcard with credentials makes Starlette echo any Origin back,
    # which permits credentialed cross-origin requests from anywhere
    # (OWASP API8). Bearer-token SPA calls do not need allow_credentials.
    origins = [o.strip() for o in settings.CORS_ALLOW_ORIGINS.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=origins != ["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )


def _setup_routes(app: FastAPI) -> None:
    """Register all routes/routers with the application."""
    app.include_router(router, prefix=settings.API_PREFIX)

    # Health check endpoint — excluded from Swagger; used only by Docker HEALTHCHECK
    @app.get("/health", include_in_schema=False)
    async def health_check():
        return {"status": "healthy"}


def _setup_exception_handlers(app: FastAPI) -> None:
    """Configure exception handlers for different error types."""
    from fastapi.responses import JSONResponse
    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request, exc):
        # The route never ran, so no "request" span exists: emit one, so the
        # request still gets its (failed) usage_events row.
        from trace.request_span import record_rejected_request
        record_rejected_request(request, 400, str(exc))
        return JSONResponse(
            status_code=400,
            content={"detail": str(exc)}
        )

    @app.exception_handler(Exception)
    async def general_exception_handler(request, exc):
        # Full traceback server-side; generic detail to the client.
        logger.error(
            f"Unhandled exception on {request.method} {request.url.path}", exc_info=exc
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error"}
        )


def _setup_openapi_security(app: FastAPI) -> None:
    """Document the gateway-injected auth headers in the OpenAPI schema."""

    def _custom_openapi():
        if app.openapi_schema:
            return app.openapi_schema
        from fastapi.openapi.utils import get_openapi
        schema = get_openapi(
            title=app.title,
            version=app.version,
            description=app.description,
            routes=app.routes,
        )
        components = schema.setdefault("components", {})
        security_schemes = components.setdefault("securitySchemes", {})
        security_schemes["bearerAuth"] = {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
        }
        security_schemes["XUserID"] = {
            "type": "apiKey",
            "in": "header",
            "name": "X-User-ID",
            "description": "User UUID injected by the gateway. Required for protected endpoints when calling the service directly (bypassing the gateway).",
        }
        security_schemes["XPermissionIDs"] = {
            "type": "apiKey",
            "in": "header",
            "name": "X-Permission-IDs",
            "description": "Comma-separated list of permission IDs injected by the gateway after token validation.",
        }
        # Quota/budget exhaustion is enforced by auth-service /auth/validate
        # (HTTP 429 at the gateway forward-auth step) — no exhaustion headers
        # reach this service.
        for path, methods in (schema.get("paths") or {}).items():
            if path in _PUBLIC_PATHS:
                continue
            for _method, op in (methods or {}).items():
                if isinstance(op, dict):
                    op.setdefault("security", [
                        {"bearerAuth": []},
                        {"XUserID": []},
                        {"XPermissionIDs": []},
                    ])
        app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = _custom_openapi  # type: ignore[assignment]


def create_inference_app() -> FastAPI:
    """
    Entry point for creating the inference service application.
    Constructs a fully configured app with all components wired.

    Returns:
        Configured FastAPI application ready to serve inference requests
    """
    # Initialize tracing FIRST so the tracer provider exists before any spans
    setup_tracing()

    app = FastAPI(
        title="AI4I Inference Service",
        description="Unified inference endpoint for NMT, ASR, OCR, NER, LLM and other task services",
        version=settings.SERVICE_VERSION,
        # API docs are opt-out: keep enabled for dev, disable in production
        # via ENABLE_DOCS=false (OWASP API8 — security misconfiguration).
        docs_url="/docs" if settings.ENABLE_DOCS else None,
        redoc_url="/redoc" if settings.ENABLE_DOCS else None,
        openapi_url="/openapi.json" if settings.ENABLE_DOCS else None,
        lifespan=_lifespan,
        # Tracing is set up by setup_tracing() above; turn off FastAPI's built-in
        # OpenTelemetry (FastAPI >= 0.142) so it adds no spans, metrics or logs.
        telemetry={"tracing": False, "metrics": False, "logs": False},
    )

    _setup_openapi_security(app)
    _setup_middleware(app)
    _setup_routes(app)
    _setup_exception_handlers(app)

    logger.info("✓ Inference service application created and configured")
    return app
