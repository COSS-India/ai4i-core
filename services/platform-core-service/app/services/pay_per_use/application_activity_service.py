"""Requests by application and API key for the Usage Dashboard's
Applications tab, for one institution or, with no tenant id, all of them:
the summary KPIs that ApplicationUsageService puts next to budget and spend,
and the Applications with Requests chart for /metering/overview.

Applications and API keys are current figures from auth-service's tables,
read via the auth_db cross-DB session, whatever the period:
- an application counts while its row exists (ACTIVE or INACTIVE:
  deleting one removes the row);
- an API key counts while it is current: not revoked (is_active) and not
  expired.

Active applications and API keys are those with at least one request in the
period (or chart bar), counted by MeteringUsageRepository as the Overview tab
counts requests (request rows; daily_usage for whole past days, usage_events
for the rest). Only current applications and keys count, so the percentages
stay within their totals. Active Applications' % leaves out applications
created after the period (on or after the IST midnight that ends its last
day), as they couldn't have had requests in it.

Figures are for the selected period only: no previous-period values or %
changes (out of scope for this release).

The chart has hourly bars for a period of up to a day (from usage_events),
daily ones up to a week and weekly ones beyond (from IST days: daily_usage
where it has them), each starting at the period's start: Last 30 Days is
1–7, 8–14, … and a partial last bar. That is coarser than the Overview's
request-volume chart (daily up to 31 days), as the Applications tab's design
asks. A weekly bar counts an application or key once however many of its
days it had requests on.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.pay_per_use.metering_usage import MeteringUsageRepository
from app.schemas.metering import Graph, GraphPoint, GraphSeries
from app.schemas.pay_per_use.application_usage import ActiveCount
from app.utils.metering_promql_builder import AbsoluteRange
from app.utils.usage_period import IST, UsagePeriod, ist_midnight

_HOUR_SECONDS = 3_600
_DAY_SECONDS = 86_400
_WEEK_SECONDS = 7 * _DAY_SECONDS


def _activity_buckets(window: AbsoluteRange) -> tuple[str, int, int, int]:
    """(step, step seconds, full-bar count, tail seconds) for the Applications with
    Requests chart: 1h up to a day, 1d up to a week, 1w beyond. Bars start at
    the period's start; a range that isn't whole steps ends in a partial bar
    of ``tail`` seconds."""
    duration = window.duration_seconds
    if duration <= _DAY_SECONDS:
        step, step_secs = "1h", _HOUR_SECONDS
    elif duration <= _WEEK_SECONDS:
        step, step_secs = "1d", _DAY_SECONDS
    else:
        step, step_secs = "1w", _WEEK_SECONDS
    n_full, tail = divmod(duration, step_secs)
    return step, step_secs, n_full, tail

# An API key is current while it is neither revoked nor expired.
CURRENT_KEY = "k.is_active AND (k.expires_at IS NULL OR k.expires_at > now())"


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
    """Current applications and API keys in scope."""
    tenant_by_app: dict[int, int]       # application id -> tenant id
    app_by_key: dict[int, int]          # current API key id -> application id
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

    # ── Inventory ─────────────────────────────────────────────────────────────

    @staticmethod
    async def _inventory(tenant_id: Optional[str], auth_db: Optional[AsyncSession]) -> _Inventory:
        """Current applications and API keys, for one institution or all.
        Empty when auth_db isn't configured or tenant_id isn't an id; a query
        that fails once auth_db exists propagates (see ApplicationUsageService)."""
        pk = tenant_pk(tenant_id)
        if auth_db is None or (tenant_id is not None and pk is None):
            return _Inventory({}, {})
        scope = " WHERE a.tenant_id = :tenant_id" if pk is not None else ""
        params = {"tenant_id": pk} if pk is not None else {}
        apps = await auth_db.execute(text(f"SELECT a.id, a.tenant_id, a.created_at FROM applications a{scope}"), params)
        keys = await auth_db.execute(
            text(
                "SELECT k.id, k.application_id FROM api_key k"
                f" JOIN applications a ON a.id = k.application_id{scope}"
                f"{' AND' if scope else ' WHERE'} {CURRENT_KEY}"
            ),
            params,
        )
        app_rows = apps.all()
        return _Inventory(
            tenant_by_app={row.id: row.tenant_id for row in app_rows},
            app_by_key={row.id: row.application_id for row in keys.all()},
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

    # ── Summary ───────────────────────────────────────────────────────────────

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

    # ── Applications with Requests chart ──────────────────────────────────────

    async def _sub_day_buckets(
        self, window: AbsoluteRange, step_secs: int, n_buckets: int, pk: Optional[int],
    ) -> list[set[tuple[int, Optional[int]]]]:
        """(application, API key) pairs with requests per hourly bar, from usage_events."""
        buckets: list[set[tuple[int, Optional[int]]]] = [set() for _ in range(n_buckets)]
        found = await self._usage.activity_buckets(window.start, window.end, step_secs, tenant_id=pk)
        for index, pairs in found.items():
            if 0 <= index < n_buckets:
                buckets[index] |= pairs
        return buckets

    async def _day_buckets(
        self, window: AbsoluteRange, step_secs: int, n_buckets: int, pk: Optional[int],
    ) -> list[set[tuple[int, Optional[int]]]]:
        """The same per daily or weekly bar, from IST days: each day goes to
        the bar holding its IST midnight."""
        buckets: list[set[tuple[int, Optional[int]]]] = [set() for _ in range(n_buckets)]
        by_day = await self._usage.aggregate(
            window.start, window.end, ("day", "application_id", "api_key_id"), tenant_id=pk,
        )
        for (day, app_id, key_id), agg in by_day.items():
            if agg.requests > 0 and app_id is not None:
                offset = (datetime.combine(day, time(), tzinfo=IST) - window.start).total_seconds()
                buckets[min(n_buckets - 1, max(0, int(offset // step_secs)))].add((app_id, key_id))
        return buckets

    async def activity_chart(
        self, tenant_id: Optional[str], period: UsagePeriod, auth_db: Optional[AsyncSession],
    ) -> Graph:
        """Applications and current API keys with at least one request per
        bar: by hour for a range of up to a day, by day up to a week, by
        week beyond; each point at its bar's start, the last bar partial when
        the range isn't whole steps. Empty bars are 0."""
        pk = tenant_pk(tenant_id)
        window = period.absolute_range
        step, step_secs, n_full, tail = _activity_buckets(window)
        n_buckets = n_full + (1 if tail else 0)

        inventory = await self._inventory(tenant_id, auth_db)
        if not inventory.tenant_by_app:
            pairs_by_bucket: list[set[tuple[int, Optional[int]]]] = [set() for _ in range(n_buckets)]
        elif step_secs < _DAY_SECONDS:
            pairs_by_bucket = await self._sub_day_buckets(window, step_secs, n_buckets, pk)
        else:
            pairs_by_bucket = await self._day_buckets(window, step_secs, n_buckets, pk)

        start_ts = int(window.start.timestamp())
        stamps = [start_ts + i * step_secs for i in range(n_buckets)]
        apps = [len({a for a, _ in pairs} & inventory.tenant_by_app.keys()) for pairs in pairs_by_bucket]
        keys = [len({k for _, k in pairs} & inventory.app_by_key.keys()) for pairs in pairs_by_bucket]
        return Graph(
            step=step,
            series=[
                GraphSeries(key="applications", label="Applications",
                            points=[GraphPoint(ts=t, value=float(v)) for t, v in zip(stamps, apps)]),
                GraphSeries(key="api_keys", label="API Keys",
                            points=[GraphPoint(ts=t, value=float(v)) for t, v in zip(stamps, keys)]),
            ],
        )
