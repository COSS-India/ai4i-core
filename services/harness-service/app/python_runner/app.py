"""The Python tool runner's HTTP API, for harness only.

POST /v1/call   run one method of a script     (CallRequest  -> RunResult)
POST /v1/check  load a script, create Tools()  (CheckRequest -> RunResult)
GET  /health    liveness

Every /v1 request needs ``Authorization: Bearer <PYTHON_RUNNER_TOKEN>``. A
script's own failure (an exception, a timeout, too much output) is a 200 with
``ok`` false; any other status means the runner did not run it.
"""

import hmac
import logging
from contextlib import asynccontextmanager
from typing import Optional

from ai4i_core.exceptions import AppError, register_exception_handlers
from ai4i_core.logging import RequestMiddleware, configure_logging
from fastapi import Depends, FastAPI, Request

from app.core.body_limit import BodySizeLimitMiddleware
from app.core.egress_config import check_egress_settings
from app.gateway.services.egress import Resolver, TransportFactory, build_egress, system_resolver
from app.gateway.services.python_tools.wire import CallRequest, CheckRequest, RunResult
from app.python_runner.config import RunnerSettings
from app.python_runner.sandbox import MontySandbox, RunnerBusy

logger = logging.getLogger(__name__)


def create_app(
    cfg: Optional[RunnerSettings] = None,
    *,
    transport_factory: Optional[TransportFactory] = None,
    resolver: Resolver = system_resolver,
) -> FastAPI:
    """``python runner_main.py`` builds it from the environment; tests pass
    settings and an in-process upstream transport."""
    cfg = cfg or RunnerSettings()
    configure_logging(service_name=cfg.service_name, log_level=cfg.log_level)
    check_egress_settings(cfg)
    _, egress_factory = build_egress(cfg, transport_factory, resolver)
    sandbox = MontySandbox(
        egress_factory=egress_factory,
        memory_mb=cfg.python_tool_memory_mb,
        max_output_bytes=cfg.upstream_max_response_bytes,
        max_workers=cfg.python_tool_max_workers,
        max_http_calls=cfg.python_tool_max_http_calls,
    )
    expected = f"Bearer {cfg.python_runner_token}".encode()

    def authorized(request: Request) -> None:
        given = request.headers.get("authorization", "").encode()
        if not hmac.compare_digest(given, expected):
            raise AppError("A valid runner token is required.", code="UNAUTHORIZED", status_code=401)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        await sandbox.aclose()

    app = FastAPI(title="Python Tool Runner", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    register_exception_handlers(app)
    # The body cap inside RequestMiddleware: outside it, a BaseHTTPMiddleware turns its 413 into a 400.
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=cfg.python_runner_max_request_bytes)
    app.add_middleware(RequestMiddleware)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "healthy", "service": cfg.service_name}

    async def run(coro) -> RunResult:
        try:
            return await coro
        except RunnerBusy as exc:
            # Not a result: the harness reads a non-200 as "the runner did not run it" (not billed).
            raise AppError(str(exc), code="RUNNER_BUSY", status_code=503) from exc

    @app.post("/v1/call", dependencies=[Depends(authorized)])
    async def call(body: CallRequest) -> RunResult:
        return await run(
            sandbox.call(body.code, body.method, body.arguments, body.timeout_s, credential=body.credential)
        )

    @app.post("/v1/check", dependencies=[Depends(authorized)])
    async def check(body: CheckRequest) -> RunResult:
        return await run(sandbox.check(body.code, body.timeout_s))

    app.state.sandbox = sandbox
    return app
