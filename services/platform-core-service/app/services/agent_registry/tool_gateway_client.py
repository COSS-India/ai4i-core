"""Client for harness-service's in-process tool gateway ``POST /internal/v1/discover``.

platform-core never calls a tool upstream itself: discovery (and its egress
checks) runs in the gateway.
"""

import logging
from typing import Any, Dict, Optional

import httpx
from pydantic import ValidationError as PydanticValidationError

from app.core.config import settings
from app.core.exceptions import AppError
from app.schemas.agent_registry.tool import DiscoverResult

logger = logging.getLogger(__name__)


async def discover(
    http_client: httpx.AsyncClient,
    *,
    source_type: str,
    endpoint_url: str,
    openapi_doc: Optional[Dict[str, Any]],
    credential: Optional[Dict[str, Any]],
) -> DiscoverResult:
    """Discovered tool definitions. The gateway's 422 (DISCOVERY_FAILED /
    EGRESS_DENIED) passes through as 422 with its code; an unreachable or
    failing gateway is 503 TOOL_GATEWAY_UNAVAILABLE."""
    url = f"{settings.tool_gateway_url.rstrip('/')}/internal/v1/discover"
    payload = {
        "source_type": source_type,
        "endpoint_url": endpoint_url,
        "openapi_doc": openapi_doc,
        "credential": credential,
    }
    try:
        resp = await http_client.post(
            url,
            json=payload,
            headers={"X-Internal-Service-Token": settings.internal_service_shared_secret or ""},
            timeout=settings.tool_gateway_timeout_seconds,
        )
    except httpx.HTTPError as exc:
        logger.warning("tool-gateway discover request failed: %s", exc)
        raise AppError("Tool gateway is unavailable.", code="TOOL_GATEWAY_UNAVAILABLE", status_code=503)

    if resp.status_code == 422:
        body = _json(resp)
        # {error_code, message}, possibly wrapped in FastAPI's {"detail": ...}
        if isinstance(body.get("detail"), dict):
            body = body["detail"]
        raise AppError(
            str(body.get("message") or "Tool discovery failed."),
            code=str(body.get("error_code") or "DISCOVERY_FAILED"),
            status_code=422,
        )
    if resp.status_code != 200:
        logger.warning("tool-gateway discover returned HTTP %s", resp.status_code)
        raise AppError("Tool gateway is unavailable.", code="TOOL_GATEWAY_UNAVAILABLE", status_code=503)

    try:
        return DiscoverResult.model_validate(_json(resp))
    except PydanticValidationError as exc:
        raise AppError(
            f"Discovered tool definitions are invalid: {exc.errors(include_url=False, include_input=False)}",
            code="DISCOVERY_FAILED",
            status_code=422,
        )


def _json(resp: httpx.Response) -> Dict[str, Any]:
    try:
        body = resp.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
