import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from app.core.config import settings
from app.routes.agent import router as agent_router
from app.routes.openai_agent import router as openai_router
from app.routes.tools import router as tools_router
from app.tools.dynamic import manager, openai_tools

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.dynamic_tools_enabled:
        logger.info("dynamic tools loaded (langchain): %s", manager.load_all())
        logger.info("dynamic tools loaded (openai): %s", openai_tools.load_all())
    yield


app = FastAPI(title="Agent Service (tool-calling POC)", lifespan=lifespan)
app.include_router(agent_router)
app.include_router(tools_router)
app.include_router(openai_router)


# OpenAPI security, same as platform-core: Bearer JWT for the gateway, and the
# gateway-injected headers for calling the service directly.
_PUBLIC_PATHS = {"/health", "/docs", "/redoc", "/openapi.json"}


def _custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
    schemes = schema.setdefault("components", {}).setdefault("securitySchemes", {})
    schemes["bearerAuth"] = {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}
    for name, header, desc in (
        ("XUserID", "X-User-ID", "User UUID injected by the gateway. Set it when calling the service directly."),
        ("XTenantID", "X-Tenant-ID", "Tenant id injected by the gateway."),
        ("XPermissionIDs", "X-Permission-IDs", "Comma-separated permission IDs injected by the gateway."),
    ):
        schemes[name] = {"type": "apiKey", "in": "header", "name": header, "description": desc}
    for path, methods in (schema.get("paths") or {}).items():
        if path in _PUBLIC_PATHS:
            continue
        for op in (methods or {}).values():
            if isinstance(op, dict):
                op.setdefault("security", [{"bearerAuth": []}, {"XUserID": []}, {"XTenantID": []}, {"XPermissionIDs": []}])
    app.openapi_schema = schema
    return schema


app.openapi = _custom_openapi  # type: ignore[assignment]


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}
