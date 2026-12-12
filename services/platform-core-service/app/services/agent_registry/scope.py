"""Caller scope for the registry: who is calling, for which tenant, and the
row-visibility rules every registry read and write goes through.

- Tenant comes from ``X-Tenant-ID``; a caller sees its own tenant's rows plus
  platform-global rows (``tenant_id`` NULL).
- A row from another tenant is reported as not found (404), never 403.
- Writes need ADMIN or TENANT_ADMIN. Global rows are created and changed by
  ADMIN only.
"""

from dataclasses import dataclass
from typing import Optional

from fastapi import Request

from app.core.exceptions import EntityNotFoundError, InsufficientPermissionsError, ValidationError
from app.core.permissions import ROLE_ADMIN, ROLE_TENANT_ADMIN, permission_ids


@dataclass(frozen=True)
class CallerScope:
    tenant_id: Optional[int]
    is_admin: bool
    can_write: bool
    user_id: Optional[str]


def caller_scope(request: Request) -> CallerScope:
    roles = permission_ids(request)
    raw_tenant = (request.headers.get("X-Tenant-ID") or "").strip()
    tenant_id: Optional[int] = None
    if raw_tenant:
        try:
            tenant_id = int(raw_tenant)
        except ValueError:
            raise ValidationError(message="X-Tenant-ID must be an integer.", code="INVALID_TENANT_ID")
    return CallerScope(
        tenant_id=tenant_id,
        is_admin=ROLE_ADMIN in roles,
        can_write=bool(roles & {ROLE_ADMIN, ROLE_TENANT_ADMIN}),
        user_id=request.headers.get("X-User-ID") or None,
    )


def require_read(scope: CallerScope) -> None:
    if scope.tenant_id is None and not scope.is_admin:
        raise InsufficientPermissionsError()


def require_write(scope: CallerScope) -> None:
    if not scope.can_write:
        raise InsufficientPermissionsError()


def require_admin(scope: CallerScope) -> None:
    if not scope.is_admin:
        raise InsufficientPermissionsError()


def ensure_visible(scope: CallerScope, row_tenant_id: Optional[int], entity: str) -> None:
    """404 unless the row is global or belongs to the caller's tenant."""
    if row_tenant_id is not None and row_tenant_id != scope.tenant_id:
        raise EntityNotFoundError(entity)


def ensure_writable(scope: CallerScope, row_tenant_id: Optional[int], entity: str) -> None:
    """Visible, and a global row additionally needs ADMIN."""
    ensure_visible(scope, row_tenant_id, entity)
    if row_tenant_id is None and not scope.is_admin:
        raise InsufficientPermissionsError()


def owning_tenant(scope: CallerScope, is_global: bool) -> Optional[int]:
    """Tenant a new row is created under: NULL for ``global`` (ADMIN only),
    else the caller's tenant, which must be present."""
    if is_global:
        require_admin(scope)
        return None
    if scope.tenant_id is None:
        raise ValidationError(
            message="X-Tenant-ID is required to create a tenant-scoped item.",
            code="TENANT_REQUIRED",
        )
    return scope.tenant_id
