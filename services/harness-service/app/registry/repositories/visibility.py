"""Visibility filters for the registry lists.

A list shows the caller's tenant's rows, platform-global ones, and other
tenants' public ones that are active and have a runnable (published or
deprecated) version; ``Owner`` narrows it. ``Owner.EVERY`` (ADMIN only,
checked by the caller) is every tenant's rows, or one tenant's. Lists are
ordered by name and return at most ``ListQuery.limit`` rows.
"""

import enum
import logging
from dataclasses import dataclass
from typing import Any, Optional, Tuple
from uuid import UUID

from sqlalchemy import and_, exists, false, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.registry.models.tool import RegistryVersionStatus, Visibility

logger = logging.getLogger(__name__)

RUNNABLE_VERSION_STATUSES = (RegistryVersionStatus.PUBLISHED.value, RegistryVersionStatus.DEPRECATED.value)
# In review: editable, and at most one per tool or agent.
OPEN_VERSION_STATUSES = (RegistryVersionStatus.DRAFT.value, RegistryVersionStatus.REVIEW_FAILED.value)


class Owner(str, enum.Enum):
    """Which rows a list returns: the caller's tenant's, everything else it can
    see (global and other tenants' public rows), both, or (ADMIN) every row
    of every tenant, private ones included."""

    MINE = "mine"
    SHARED = "shared"
    ALL = "all"
    EVERY = "every"


@dataclass(frozen=True)
class ListQuery:
    # Most rows returned (REGISTRY_LIST_LIMIT). A list query fetches one more
    # (fetch_limit) so cut() can tell the caller the list was cut.
    limit: int
    owner: Owner = Owner.ALL
    # Owner.EVERY only: one tenant's rows.
    tenant_id: Optional[int] = None

    @property
    def fetch_limit(self) -> int:
        return self.limit + 1

    def cut(self, rows: list) -> Tuple[list, bool]:
        """The rows to return, and whether the list stopped at ``limit``."""
        if len(rows) <= self.limit:
            return rows, False
        logger.warning("Registry list cut at %d rows; raise REGISTRY_LIST_LIMIT to list more", self.limit)
        return rows[: self.limit], True


@dataclass(frozen=True)
class VisibleRows:
    """How one registry table expresses visibility.

    ``runnable`` is a correlated EXISTS over the table's versions; ``usable``
    limits other tenants' public rows to ones they can use (e.g. active);
    ``has_global`` is False for tables without global rows (agents)."""

    model: Any
    runnable: Any
    usable: Any
    has_global: bool = True


def runnable_exists(version_model, fk_name: str, parent_id_column):
    """EXISTS a published or deprecated version of the outer row. The versions
    table is aliased, so a query that also selects versions doesn't correlate it."""
    versions = aliased(version_model)
    return exists().where(
        getattr(versions, fk_name) == parent_id_column, versions.status.in_(RUNNABLE_VERSION_STATUSES)
    )


async def has_version_in(
    db: AsyncSession, version_model, fk_column, parent_id: UUID, statuses: Tuple[str, ...] = RUNNABLE_VERSION_STATUSES
) -> bool:
    """Whether the tool, agent or skill ``parent_id`` has a version in one of ``statuses``."""
    stmt = select(exists().where(fk_column == parent_id, version_model.status.in_(statuses)))
    return bool((await db.execute(stmt)).scalar())


def visible_filter(rows: VisibleRows, tenant_id: Optional[int], query: ListQuery):
    """WHERE clause for the rows ``query`` lists to a caller of ``tenant_id``."""
    m, owner = rows.model, query.owner
    if owner is Owner.EVERY:
        return m.tenant_id == query.tenant_id if query.tenant_id is not None else true()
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
    return or_(*groups) if groups else false()
