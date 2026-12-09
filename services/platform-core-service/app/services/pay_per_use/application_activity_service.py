"""Requests figures for the Usage Dashboard's Applications tab, for one
institution or, with no tenant id, all of them: the summary KPIs that
ApplicationUsageService puts next to budget and spend.

Applications are current figures from auth-service's tables, read via the
auth_db cross-DB session, whatever the period: an application counts while
its row exists (ACTIVE or INACTIVE: deleting one removes the row).

Active applications are those with at least one request in the period,
counted by MeteringUsageRepository as the Overview tab counts requests
(request rows; daily_usage for whole past days, usage_events for the rest).
Only current applications count, so the percentage stays within the total.
It leaves out applications created after the period (on or after the IST
midnight that ends its last day), as they couldn't have had requests in it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.pay_per_use.metering_usage import MeteringUsageRepository
from app.schemas.pay_per_use.application_usage import ActiveCount
from app.utils.usage_period import UsagePeriod, ist_midnight


def _pct(part: int, whole: int) -> float:
    return part / whole * 100 if whole else 0.0


def tenant_pk(tenant_id: Optional[str]) -> Optional[int]:
    """applications.tenant_id and usage_events/daily_usage.tenant_id are
    integers; asyncpg won't coerce a string bind param."""
    return int(tenant_id) if tenant_id and tenant_id.isdigit() else None


def _created_cutoff(period: UsagePeriod) -> datetime:
    """Applications created at or after this were created after the period:
    the IST midnight ending its last day, so none is for a period running up
    to now."""
    return ist_midnight(period.to_date + timedelta(days=1))


@dataclass
class _Inventory:
    """Current applications in scope."""
    tenant_by_app: dict[int, int]       # application id -> tenant id
    created_by_app: dict[int, datetime] = field(default_factory=dict)    # application id -> created_at

    def created_before(self, cutoff: datetime) -> set[int]:
        return {app for app, created in self.created_by_app.items() if created < cutoff}


@dataclass
class SummaryFigures:
    institution_count: int
    active_applications: ActiveCount


class ApplicationActivityService:
    def __init__(self, usage: MeteringUsageRepository) -> None:
        self._usage = usage

    @staticmethod
    async def _inventory(tenant_id: Optional[str], auth_db: Optional[AsyncSession]) -> _Inventory:
        """Current applications, for one institution or all. Empty when
        auth_db isn't configured or tenant_id isn't an id; a query that fails
        once auth_db exists propagates (see ApplicationUsageService)."""
        pk = tenant_pk(tenant_id)
        if auth_db is None or (tenant_id is not None and pk is None):
            return _Inventory({})
        scope = " WHERE a.tenant_id = :tenant_id" if pk is not None else ""
        params = {"tenant_id": pk} if pk is not None else {}
        apps = await auth_db.execute(text(f"SELECT a.id, a.tenant_id, a.created_at FROM applications a{scope}"), params)
        app_rows = apps.all()
        return _Inventory(
            tenant_by_app={row.id: row.tenant_id for row in app_rows},
            created_by_app={row.id: row.created_at for row in app_rows},
        )

    @staticmethod
    async def _institution_count(tenant_id: Optional[str], auth_db: Optional[AsyncSession]) -> int:
        """Institutions in scope, with or without applications, as the
        Overview counts them."""
        pk = tenant_pk(tenant_id)
        if auth_db is None or (tenant_id is not None and pk is None):
            return 0
        if pk is None:
            result = await auth_db.execute(text("SELECT COUNT(*) FROM tenants"))
        else:
            result = await auth_db.execute(
                text("SELECT COUNT(*) FROM tenants WHERE id = :tenant_id"), {"tenant_id": pk},
            )
        return int(result.scalar_one())

    async def _active_apps(self, period: UsagePeriod, pk: Optional[int], inventory: _Inventory) -> set[int]:
        """Current applications with requests in the period."""
        if not inventory.tenant_by_app:
            return set()    # nothing could count: skip the usage query
        rows = await self._usage.aggregate(period.start, period.end, ("application_id",), tenant_id=pk)
        return {app_id for (app_id,), agg in rows.items() if agg.requests > 0 and app_id in inventory.tenant_by_app}

    async def summary(
        self, tenant_id: Optional[str], period: UsagePeriod, auth_db: Optional[AsyncSession],
    ) -> SummaryFigures:
        """The KPIs for /usage-applications-summary."""
        inventory = await self._inventory(tenant_id, auth_db)
        active = await self._active_apps(period, tenant_pk(tenant_id), inventory)
        # An application with requests counts even if its clock says it's newer.
        eligible = inventory.created_before(_created_cutoff(period)) | active
        return SummaryFigures(
            institution_count=await self._institution_count(tenant_id, auth_db),
            active_applications=ActiveCount(
                count=len(active), outOf=len(eligible), percentage=_pct(len(active), len(eligible)),
            ),
        )
