"""Request-scoped auth headers, forwarded to auth-service when a tool calls
it. Same pattern as agent-service: a contextvar, so tool functions stay plain
functions instead of needing the request threaded through every call.
"""
from contextvars import ContextVar

from fastapi import Request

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
