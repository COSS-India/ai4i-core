"""Rules shared by the tool-server, agent and skill visibility changes.

- Only the owner tenant's ADMIN or TENANT_ADMIN changes visibility
  (``ensure_writable``); platform-global rows have none to change.
- A public item reaches other institutions only once something of it is
  published, so an item can be made public while it is still in review.
- Making a public item private needs ``confirm``: the first call answers 409
  CONFIRMATION_REQUIRED, saying what other institutions still use. Messages
  are written for the person changing it (institution, not tenant).
"""

from typing import Any, Optional
from uuid import UUID

from ai4i_core.exceptions import AppError

from app.registry.models.tool import Visibility
from app.registry.schemas.sharing import VisibilityData, VisibilityUpdate


def current_visibility(row: Any) -> str:
    return getattr(row.visibility, "value", row.visibility)


def ensure_tenant_scoped(row_tenant_id: Optional[int], label: str) -> None:
    if row_tenant_id is None:
        raise AppError(
            f"{label} is platform-wide and visible to every institution; it has no visibility to change.",
            code="VISIBILITY_NOT_APPLICABLE",
            status_code=409,
        )


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def require_confirmation(body: VisibilityUpdate, label: str, in_use: Optional[tuple] = None) -> None:
    """``in_use`` is (agent versions, tenants) of other tenants still bound to the item."""
    if body.confirm:
        return
    if in_use and in_use[0]:
        versions, tenants = in_use
        impact = (
            f"{_count(versions, 'agent version')} of {_count(tenants, 'other institution')} "
            f"{'uses' if versions == 1 else 'use'} it and will be refused when calling it."
        )
    else:
        impact = "Other institutions will no longer find or use it."
    raise AppError(
        f"{label} is shared with every institution. {impact}",
        code="CONFIRMATION_REQUIRED",
        status_code=409,
    )


def is_making_private(body: VisibilityUpdate) -> bool:
    return body.visibility == Visibility.PRIVATE.value


def result(row_id: UUID, visibility: str) -> VisibilityData:
    return VisibilityData(id=row_id, visibility=visibility)
