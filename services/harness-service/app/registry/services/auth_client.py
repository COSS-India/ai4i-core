"""Client for auth-service agent revocation (``/internal/agents/{id}/revoke``).

A suspended or retired agent's run tokens stop validating at once; reactivation
lifts the block.
"""

import logging
from uuid import UUID

import httpx

from app.core import errors as ec
from app.core.config import settings

logger = logging.getLogger(__name__)


async def set_agent_revoked(http_client: httpx.AsyncClient, agent_id: UUID, revoked: bool) -> None:
    url = f"{settings.auth_service_url.rstrip('/')}/internal/agents/{agent_id}/revoke"
    try:
        resp = await http_client.request(
            "POST" if revoked else "DELETE",
            url,
            headers={"X-Internal-Service-Token": settings.internal_service_token},
            timeout=settings.internal_http_timeout_s,
        )
    except httpx.HTTPError as exc:
        logger.warning("auth-service agent revoke request failed: %s", exc)
        raise ec.UpstreamUnavailable("Auth service is unavailable.") from exc
    if resp.status_code != 204:
        logger.warning("auth-service agent revoke returned HTTP %s", resp.status_code)
        raise ec.UpstreamUnavailable("Auth service is unavailable.")
