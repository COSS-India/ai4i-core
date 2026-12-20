"""Page requests for the registry lists: opaque cursors over (name, id)."""

import base64
import binascii
import json
from typing import List, Optional, Tuple
from uuid import UUID

from fastapi import Query

from app.core.exceptions import ValidationError
from app.repositories.agent_registry.visibility import Owner, PageQuery
from app.schemas.agent_registry.sharing import PAGE_LIMIT_DEFAULT, PAGE_LIMIT_MAX, OwnerFilter


def encode_cursor(name: str, row_id: UUID) -> str:
    raw = json.dumps([name, str(row_id)], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode()


def _decode_cursor(cursor: str) -> Tuple[str, UUID]:
    try:
        name, row_id = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        if not isinstance(name, str):
            raise ValueError("name is not a string")
        return name, UUID(row_id)
    except (ValueError, TypeError, binascii.Error) as exc:  # bad base64, JSON, shape or UUID
        raise ValidationError(message="cursor is not a value returned as next_cursor.", code="INVALID_CURSOR") from exc


def page_query(
    limit: int, owner: str, cursor: Optional[str], q: Optional[str], tenant_id: Optional[int] = None
) -> PageQuery:
    if tenant_id is not None and owner != Owner.EVERY.value:
        raise ValidationError(message="tenant_id needs owner=every.", code="INVALID_PARAMETER")
    term = (q or "").strip()
    return PageQuery(
        limit=limit,
        owner=Owner(owner),
        after=_decode_cursor(cursor) if cursor else None,
        name_contains=term or None,
        tenant_id=tenant_id,
    )


def next_cursor(page_rows: List[Tuple[UUID, str]], has_more: bool) -> Optional[str]:
    """Cursor after the page's last (id, name) row, or None on the last page."""
    if not has_more or not page_rows:
        return None
    row_id, name = page_rows[-1]
    return encode_cursor(name, row_id)


def page_params(
    limit: int = Query(PAGE_LIMIT_DEFAULT, ge=1, le=PAGE_LIMIT_MAX, description="Rows per page."),
    cursor: Optional[str] = Query(None, max_length=1024, description="next_cursor of the previous page."),
    owner: OwnerFilter = Query(
        "all",
        description="mine: the caller's tenant's; shared: global and other tenants' public ones; all: both; "
        "every (ADMIN): every tenant's, private ones included.",
    ),
    q: Optional[str] = Query(None, max_length=128, description="Name contains (case-insensitive)."),
    tenant_id: Optional[int] = Query(None, ge=1, description="With owner=every: one tenant's rows."),
) -> PageQuery:
    """FastAPI dependency for the registry list endpoints."""
    return page_query(limit, owner, cursor, q, tenant_id)
