"""A model service's tool capability, from platform-core's model management
(GET /internal/model-services/{service_id}/capability). Read only when an agent
version is published; the run path uses the snapshot stored on the version."""

import logging
from typing import Optional
from urllib.parse import quote

import httpx
from ai4i_core.exceptions import AppError

from app.core.config import settings
from app.registry.services.publish_validation import ModelServiceInfo

logger = logging.getLogger(__name__)


async def fetch(http_client: httpx.AsyncClient, service_id: str) -> Optional[ModelServiceInfo]:
    """None when the service doesn't exist; 503 UPSTREAM_ERROR when model management can't answer."""
    url = f"{settings.platform_core_url.rstrip('/')}/internal/model-services/{quote(service_id, safe='/')}/capability"
    try:
        resp = await http_client.get(
            url,
            headers={"X-Internal-Service-Token": settings.internal_service_token},
            timeout=settings.internal_http_timeout_s,
        )
    except httpx.HTTPError as exc:
        logger.warning("Model capability request for %s failed: %s", service_id, exc)
        raise AppError("Model management is unavailable.", code="UPSTREAM_ERROR", status_code=503) from exc
    if resp.status_code == 404:
        return None
    if resp.status_code != 200:
        logger.warning("Model capability for %s answered HTTP %s", service_id, resp.status_code)
        raise AppError("Model management is unavailable.", code="UPSTREAM_ERROR", status_code=503)
    try:
        body = resp.json()
        return ModelServiceInfo(
            is_published=bool(body["published"]),
            supports_tools=bool(body["supports_tools"]),
            supports_parallel_tool_calls=bool(body["supports_parallel_tool_calls"]),
        )
    except (ValueError, KeyError, TypeError) as exc:
        logger.warning("Model capability for %s is not a capability response: %s", service_id, exc)
        raise AppError("Model management is unavailable.", code="UPSTREAM_ERROR", status_code=503) from exc
