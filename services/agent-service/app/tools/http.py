"""Shared HTTP helper for the admin-API tools. Forwards the caller's identity."""
from typing import Any, Optional

import httpx

from app.core.config import settings
from app.core.context import forwarded_headers


def _outgoing_headers() -> dict[str, str]:
    headers = forwarded_headers.get()
    if settings.downstream_via_gateway:
        return {k: v for k, v in headers.items() if k == "Authorization"}
    return headers


async def get_json(base_url: str, path: str, params: Optional[dict[str, Any]] = None) -> Any:
    clean = {k: v for k, v in (params or {}).items() if v is not None}
    async with httpx.AsyncClient(base_url=base_url, timeout=settings.tool_http_timeout_seconds) as client:
        resp = await client.get(path, params=clean, headers=_outgoing_headers())
        resp.raise_for_status()
        return resp.json()
