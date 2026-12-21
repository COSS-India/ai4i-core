"""Query parameters shared by the registry list endpoints."""

from typing import Optional

from fastapi import Query

from app.core.config import settings
from app.core.exceptions import ValidationError
from app.repositories.agent_registry.visibility import ListQuery, Owner
from app.schemas.agent_registry.sharing import OwnerFilter


def list_query(owner: str = "all", tenant_id: Optional[int] = None) -> ListQuery:
    if tenant_id is not None and owner != Owner.EVERY.value:
        raise ValidationError(message="tenant_id needs owner=every.", code="INVALID_PARAMETER")
    return ListQuery(limit=settings.registry_list_limit, owner=Owner(owner), tenant_id=tenant_id)


def list_params(
    owner: OwnerFilter = Query(
        "all",
        description="mine: the caller's tenant's; shared: global and other tenants' public ones; all: both; "
        "every (ADMIN): every tenant's, private ones included.",
    ),
    tenant_id: Optional[int] = Query(None, ge=1, description="With owner=every: one tenant's rows."),
) -> ListQuery:
    """FastAPI dependency for the registry list endpoints."""
    return list_query(owner, tenant_id)
