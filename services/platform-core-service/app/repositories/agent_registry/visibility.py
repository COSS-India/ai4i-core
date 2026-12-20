"""Visibility filters and keyset pages for the registry lists.

A list shows three groups of rows: the caller's tenant's, platform-global
ones, and other tenants' public ones that have a runnable (published or
deprecated) version. ``Owner.EVERY`` (ADMIN only, checked by the caller) is
every row of every tenant, or of one tenant. Each group is its own index-ordered query; the page is
the first ``limit`` rows of their union by (name, id). Only the public group
grows with the number of tenants, and ``ix_<table>_public_name`` serves it in
order.
"""

import enum
from dataclasses import dataclass
from typing import Any, List, Optional, Tuple
from uuid import UUID

from sqlalchemy import and_, exists, select, true, tuple_, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_registry.tool import RegistryVersionStatus, Visibility

RUNNABLE_VERSION_STATUSES = (RegistryVersionStatus.PUBLISHED.value, RegistryVersionStatus.DEPRECATED.value)


class Owner(str, enum.Enum):
    """Which rows a list returns: the caller's tenant's, everything else it can
    see (global and other tenants' public rows), both, or (ADMIN) every row
    of every tenant, private ones included."""

    MINE = "mine"
    SHARED = "shared"
    ALL = "all"
    EVERY = "every"


@dataclass(frozen=True)
class PageQuery:
    limit: int
    owner: Owner = Owner.ALL
    after: Optional[Tuple[str, UUID]] = None
    name_contains: Optional[str] = None
    # Owner.EVERY only: one tenant's rows.
    tenant_id: Optional[int] = None


@dataclass(frozen=True)
class VisibleRows:
    """How one registry table expresses visibility.

    ``runnable`` is a correlated EXISTS over the table's versions;
    ``usable`` limits other tenants' public rows to ones they can use (e.g.
    active); ``has_global`` is False for tables without global rows (agents);
    ``extra`` filters every group (e.g. a status filter)."""

    model: Any
    runnable: Any
    usable: Any
    has_global: bool = True
    extra: Tuple[Any, ...] = ()


def runnable_exists(version_model, fk_column, parent_id_column):
    return exists().where(fk_column == parent_id_column, version_model.status.in_(RUNNABLE_VERSION_STATUSES))


async def has_version_in(
    db: AsyncSession, version_model, fk_column, parent_id: UUID, statuses: Tuple[str, ...] = RUNNABLE_VERSION_STATUSES
) -> bool:
    """Whether the tool, agent or skill ``parent_id`` has a version in one of ``statuses``."""
    stmt = select(exists().where(fk_column == parent_id, version_model.status.in_(statuses)))
    return bool((await db.execute(stmt)).scalar())


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _groups(rows: VisibleRows, tenant_id: Optional[int], page: PageQuery) -> List[Any]:
    m, owner = rows.model, page.owner
    if owner is Owner.EVERY:
        return [m.tenant_id == page.tenant_id if page.tenant_id is not None else true()]
    groups = []
    if owner in (Owner.MINE, Owner.ALL) and tenant_id is not None:
        groups.append(m.tenant_id == tenant_id)
    if owner in (Owner.SHARED, Owner.ALL):
        if rows.has_global:
            groups.append(m.tenant_id.is_(None))
        public = and_(m.visibility == Visibility.PUBLIC.value, m.tenant_id.is_not(None), rows.usable, rows.runnable)
        if tenant_id is not None:
            public = and_(public, m.tenant_id != tenant_id)
        groups.append(public)
    return groups


async def visible_page_ids(
    db: AsyncSession, rows: VisibleRows, tenant_id: Optional[int], page: PageQuery
) -> Tuple[List[Tuple[UUID, str]], bool]:
    """(id, name) of one page's rows in (name, id) order, and whether more
    rows follow."""
    m = rows.model
    shared_filters = list(rows.extra)
    if page.after is not None:
        shared_filters.append(tuple_(m.name, m.id) > tuple_(*page.after))
    if page.name_contains:
        shared_filters.append(m.name.ilike(f"%{_escape_like(page.name_contains)}%", escape="\\"))

    groups = _groups(rows, tenant_id, page)
    if not groups:
        return [], False
    fetch = page.limit + 1
    parts = [
        select(m.id, m.name).where(group, *shared_filters).order_by(m.name, m.id).limit(fetch)
        for group in groups
    ]
    union = union_all(*parts).subquery()
    stmt = select(union.c.id, union.c.name).order_by(union.c.name, union.c.id).limit(fetch)
    rows = [(row_id, name) for row_id, name in (await db.execute(stmt)).all()]
    return rows[: page.limit], len(rows) > page.limit


def order_like(ids: List[UUID], items: List[Any], key=lambda item: item.id) -> List[Any]:
    """``items`` in the order of ``ids`` (a page query's order)."""
    by_id = {key(item): item for item in items}
    return [by_id[i] for i in ids if i in by_id]
