"""Binding lookup on platform-core (impl-contract.md §1, internal routes)."""

import logging
from typing import Optional
from urllib.parse import quote

import httpx
from cachetools import TTLCache
from pydantic import ValidationError

from app.gateway.core import error_codes as ec
from app.gateway.schemas import Binding

logger = logging.getLogger(__name__)


class RegistryUnavailable(Exception):
    pass


class BindingNotShared(Exception):
    """The tool is bound, but its owner no longer shares it with the run's
    tenant (platform-core 403 TOOL_NOT_SHARED)."""


def _is_not_shared(response: httpx.Response) -> bool:
    if response.status_code != 403:
        return False
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        return False
    return isinstance(detail, dict) and detail.get("code") == ec.TOOL_NOT_SHARED


class BindingResolver:
    def __init__(
        self,
        client: httpx.AsyncClient,
        platform_core_url: str,
        internal_token: str,
        ttl_s: int,
        max_entries: int,
    ):
        self._client = client
        self._base = platform_core_url.rstrip("/")
        self._token = internal_token
        self._cache: TTLCache[tuple[int, str, str], Binding] = TTLCache(maxsize=max_entries, ttl=ttl_s)

    async def resolve(self, tenant_id: int, agent_version_id: str, exposed_name: str) -> Optional[Binding]:
        """Returns the binding, or None when it isn't bound for this tenant.
        Raises BindingNotShared when it is bound but no longer shared; neither
        outcome is cached, so sharing it again takes effect at once."""
        key = (tenant_id, agent_version_id, exposed_name)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        url = (
            f"{self._base}/internal/agent-versions/{quote(agent_version_id, safe='')}"
            f"/tools/{quote(exposed_name, safe='')}"
        )
        try:
            response = await self._client.get(
                url,
                params={"tenant_id": tenant_id},
                headers={"X-Internal-Service-Token": self._token},
            )
        except httpx.HTTPError as exc:
            logger.warning("platform-core binding lookup failed: %s", type(exc).__name__)
            raise RegistryUnavailable() from exc
        if response.status_code == 404:
            return None
        if _is_not_shared(response):
            raise BindingNotShared()
        if response.status_code != 200:
            logger.warning("platform-core binding lookup returned HTTP %s", response.status_code)
            raise RegistryUnavailable()
        try:
            binding = Binding.model_validate(response.json())
        except ValidationError as exc:
            # A contract mismatch with platform-core, not an outage: log where it is.
            # Binding hides input values in errors, so the traceback has no credential.
            logger.exception(
                "platform-core returned a binding that does not match the contract: %s",
                [(".".join(map(str, e["loc"])), e["type"]) for e in exc.errors()],
            )
            raise RegistryUnavailable() from exc
        except ValueError as exc:
            logger.exception("platform-core returned a non-JSON binding response")
            raise RegistryUnavailable() from exc
        self._cache[key] = binding
        return binding
