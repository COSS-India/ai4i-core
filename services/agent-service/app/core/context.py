"""Request-scoped state the tools need but the LLM must never see.

Auth follows the rest of the platform: the client sends `Authorization` to the
gateway, the gateway validates it (auth-service /auth/validate) and adds the
caller's identity as X-* headers. platform-core and auth-service trust those
headers. The agent calls them directly, so it forwards the same headers, and
the tools see only what the caller is allowed to see.

A contextvar carries them into the tool coroutines, including the ones
ToolNode starts concurrently.
"""
from contextvars import ContextVar

from fastapi import Request

# Gateway-injected identity (infrastructure/nginx/nginx.conf) plus the original
# credential, so a downstream that re-validates still can.
FORWARDED_HEADERS = (
    "Authorization",
    "X-User-ID",
    "X-Tenant-ID",
    "X-Tenant-Name",
    "X-Permission-IDs",
    "X-User-Plan",
)

forwarded_headers: ContextVar[dict[str, str]] = ContextVar("forwarded_headers", default={})


def caller_headers(request: Request) -> dict[str, str]:
    """FastAPI dependency: the caller's auth headers, ready to forward."""
    return {h: request.headers[h] for h in FORWARDED_HEADERS if h in request.headers}
