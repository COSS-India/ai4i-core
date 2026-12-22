"""Binding lookup in the agent registry (same process, ai4iplatform_core)."""

import logging
import uuid
from typing import Any, Awaitable, Callable, Optional

from ai4i_core.exceptions import AppError, EntityNotFoundError
from cachetools import TTLCache
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.gateway.core import error_codes as ec
from app.gateway.schemas import Binding
from app.registry.database import session_factory

logger = logging.getLogger(__name__)


class RegistryUnavailable(Exception):
    pass


class BindingNotShared(Exception):
    """The tool is bound, but its owner no longer shares it with the run's
    tenant (registry TOOL_NOT_SHARED)."""


# (tenant_id, agent_version_id, exposed_name) -> the registry's ResolvedToolBinding.
BindingLookup = Callable[[int, uuid.UUID, str], Awaitable[Any]]


async def lookup_binding(tenant_id: int, agent_version_id: uuid.UUID, exposed_name: str) -> Any:
    # Imported here: the registry's services import the gateway's executor.
    from app.registry.services.resolve import resolve_bound_tool

    async with session_factory()() as session:
        return await resolve_bound_tool(session, agent_version_id, exposed_name, tenant_id)


class BindingResolver:
    def __init__(self, lookup: BindingLookup, ttl_s: int, max_entries: int):
        self._lookup = lookup
        self._cache: TTLCache[tuple[int, str, str], Binding] = TTLCache(maxsize=max_entries, ttl=ttl_s)

    async def resolve(self, tenant_id: int, agent_version_id: str, exposed_name: str) -> Optional[Binding]:
        """Returns the binding, or None when it isn't bound for this tenant.
        Raises BindingNotShared when it is bound but no longer shared; neither
        outcome is cached, so sharing it again takes effect at once."""
        key = (tenant_id, agent_version_id, exposed_name)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        try:
            version_id = uuid.UUID(agent_version_id)
        except ValueError:
            return None
        try:
            resolved = await self._lookup(tenant_id, version_id, exposed_name)
        except EntityNotFoundError:
            return None
        except AppError as exc:
            if exc.code == ec.TOOL_NOT_SHARED:
                raise BindingNotShared() from exc
            logger.warning("Binding lookup failed: %s", exc.code)
            raise RegistryUnavailable() from exc
        except (SQLAlchemyError, OSError) as exc:
            logger.warning("Binding lookup failed: %s", type(exc).__name__)
            raise RegistryUnavailable() from exc
        try:
            binding = Binding.model_validate(resolved.model_dump(mode="json"))
        except ValidationError as exc:
            # Binding hides input values in errors, so the traceback has no credential.
            logger.exception(
                "Registry binding does not match the gateway contract: %s",
                [(".".join(map(str, e["loc"])), e["type"]) for e in exc.errors()],
            )
            raise RegistryUnavailable() from exc
        self._cache[key] = binding
        return binding
