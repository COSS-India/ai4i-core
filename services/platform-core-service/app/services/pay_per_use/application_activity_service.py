"""Requests by application and API key for the Usage Dashboard's
Applications tab: the request figures that ApplicationUsageService puts
next to budget and spend (one institution), and the Applications with
Requests chart for /metering/overview (one institution or, for an admin
with no tenant id, all of them).

Applications and API keys are current figures from auth-service's tables,
read via the auth_db cross-DB session, whatever the period:
- an application counts while its row exists (ACTIVE or INACTIVE:
  deleting one removes the row);
- an API key counts while it is current: not revoked (is_active) and not
  expired.

Active applications and API keys are those with at least one request in the
period, counted by MeteringUsageRepository as the Overview tab counts
requests (request rows; daily_usage for whole past days, usage_events for the
rest). Only current applications and keys count, so the percentages stay
within their totals. Active Applications' % leaves out applications created
after the period (on or after the IST midnight that ends its last day), as
they couldn't have had requests in it; those rows are flagged
createdAfterPeriod.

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

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.pay_per_use.metering_usage import MeteringUsageRepository, UsageAgg
from app.schemas.metering import Graph, GraphPoint, GraphSeries
from app.schemas.pay_per_use.application_usage import (
    ActiveCount,
    AllInstitutionsApplicationRow,
    AllInstitutionsApplications,
    ApplicationRequestPerformance,
    ApplicationRequests,
    CountPercent,
    FallbackCount,
    InstitutionApplications,
    TopApplication,
)
from app.utils.metering_promql_builder import AbsoluteRange, step_for_duration
from app.utils.usage_period import IST, UsagePeriod, ist_midnight

_HOUR_SECONDS = 3_600
_DAY_SECONDS = 86_400
_WEEK_SECONDS = 7 * _DAY_SECONDS


_STEP_SECONDS = {"1h": _HOUR_SECONDS, "1d": _DAY_SECONDS, "1w": _WEEK_SECONDS}


def _activity_buckets(window: AbsoluteRange) -> tuple[str, int, int, int]:
    """(step, step seconds, full-bar count, tail seconds) for the Applications with
    Requests chart, with the Overview's request_volume steps (step_for_duration):
    1h up to a day, 1d up to 31 days, 1w beyond. Bars start at the period's
    start; a range that isn't whole steps ends in a partial bar of ``tail`` seconds."""
    duration = window.duration_seconds
    step = step_for_duration(duration)
    step_secs = _STEP_SECONDS[step]
    n_full, tail = divmod(duration, step_secs)
    return step, step_secs, n_full, tail

# How many applications /usage-tenants' topApplications lists (Top 5 and Top 10).
TOP_APPLICATIONS = 10

# An API key is current while it is neither revoked nor expired.
CURRENT_KEY = "k.is_active AND (k.expires_at IS NULL OR k.expires_at > now())"


def _add(total: UsageAgg, agg: UsageAgg) -> None:
    """Add agg's requests, failures and fallbacks to total."""
    total.requests += agg.requests
    total.failed += agg.failed
    total.fallback += agg.fallback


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
    created_by_app: dict[int, Optional[datetime]] = field(default_factory=dict)    # application id -> created_at

    def created_before(self, cutoff: datetime) -> set[int]:
        """An application without a created_at counts as created before."""
        return {app for app, created in self.created_by_app.items() if created is None or created < cutoff}


@dataclass
class SummaryFigures:
    active_applications: ActiveCount


@dataclass
class InstitutionFigures:
    """Applications and requests per institution (tenant id) and over all."""
    by_tenant: dict[int, InstitutionApplications]
    overall: AllInstitutionsApplications
    top_applications: list[TopApplication] = field(default_factory=list)
    # Every current application across all institutions (unfiltered).
    applications: list[AllInstitutionsApplicationRow] = field(default_factory=list)
    all_requests: int = 0


@dataclass
class ApplicationRows:
    """Request figures per current application in scope."""
    by_app: dict[int, ApplicationRequests]
    tenant_by_app: dict[int, int]
    total_requests: int


@dataclass
class KeyRequests:
    """One API key's requests in the period."""
    requests: CountPercent
    successful: CountPercent
    failed: CountPercent


# The Applications table's Show filter: which applications to list.
# only_failed is applications whose every request failed.
SHOW_FILTERS: dict[str, Callable[[ApplicationRequests], bool]] = {
    "all": lambda row: True,
    "with_requests": lambda row: row.requests.count > 0,
    "without_requests": lambda row: row.requests.count == 0,
    "only_failed": lambda row: row.requests.count > 0 and row.successful.count == 0,
}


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
            active_applications=ActiveCount(
                count=len(active), outOf=len(eligible), percentage=_pct(len(active), len(eligible)),
            ),
        )

    # ── All institutions (/usage-tenants) ─────────────────────────────────────

    @staticmethod
    async def _institution_count(auth_db: Optional[AsyncSession]) -> int:
        """Every institution, with or without applications."""
        if auth_db is None:
            return 0
        return int((await auth_db.execute(text("SELECT COUNT(*) FROM tenants"))).scalar_one())

    @staticmethod
    async def _application_rows(
        inventory: _Inventory, agg_by_app: dict[int, UsageAgg], all_requests: int,
        cutoff: datetime, auth_db: Optional[AsyncSession],
    ) -> list[AllInstitutionsApplicationRow]:
        """Every current application with its institution and requests, for
        the All Institutions applications table and Top Applications."""
        if auth_db is None or not inventory.tenant_by_app:
            return []
        rows = (await auth_db.execute(text(
            "SELECT a.id, a.name, a.tenant_id, t.organisation FROM applications a"
            " LEFT JOIN tenants t ON t.id = a.tenant_id"
        ))).all()
        created_before = inventory.created_before(cutoff)
        result = []
        for r in rows:
            if r.id not in inventory.tenant_by_app:
                continue    # created since the inventory was read
            agg = agg_by_app.get(r.id, UsageAgg())
            result.append(AllInstitutionsApplicationRow(
                applicationId=r.id,
                name=r.name,
                tenantId=str(r.tenant_id),
                tenantName=r.organisation or str(r.tenant_id),
                requests=CountPercent(count=agg.requests, percentage=_pct(agg.requests, all_requests)),
                successful=CountPercent(count=agg.successful, percentage=_pct(agg.successful, agg.requests)),
                failed=CountPercent(count=agg.failed, percentage=_pct(agg.failed, agg.requests)),
                fallback=FallbackCount(count=agg.fallback, rate=_pct(agg.fallback, agg.requests)),
                createdAfterPeriod=r.id not in created_before and agg.requests == 0,
            ))
        return result

    @staticmethod
    def _top_applications(rows: list[AllInstitutionsApplicationRow]) -> list[TopApplication]:
        """The TOP_APPLICATIONS applications with the most requests, most
        first (ties by name, then id)."""
        ranked = sorted(
            (r for r in rows if r.requests.count > 0),
            key=lambda r: (-r.requests.count, r.name.lower(), r.applicationId),
        )
        return [
            TopApplication(
                applicationId=r.applicationId, name=r.name, tenantId=r.tenantId,
                tenantName=r.tenantName, requests=r.requests,
            )
            for r in ranked[:TOP_APPLICATIONS]
        ]

    @staticmethod
    def _institution_applications(
        apps: set[int], active: set[int], eligible: set[int], agg: UsageAgg, all_requests: int,
    ) -> InstitutionApplications:
        return InstitutionApplications(
            totalApplications=len(apps),
            activeApplications=ActiveCount(
                count=len(active), outOf=len(eligible), percentage=_pct(len(active), len(eligible)),
            ),
            requests=CountPercent(count=agg.requests, percentage=_pct(agg.requests, all_requests)),
            successful=CountPercent(count=agg.successful, percentage=_pct(agg.successful, agg.requests)),
            failed=CountPercent(count=agg.failed, percentage=_pct(agg.failed, agg.requests)),
            fallback=FallbackCount(count=agg.fallback, rate=_pct(agg.fallback, agg.requests)),
        )

    async def institution_figures(
        self, period: UsagePeriod, auth_db: Optional[AsyncSession], type_ids: Optional[list[int]] = None,
    ) -> InstitutionFigures:
        """Every institution's applications and requests in the period, for
        /usage-tenants, and every current application across them (the
        applications table and the ones with the most requests). An institution's requests include its deleted applications', as
        /usage-applications' totalRequests does; type_ids narrows the requests
        (and so which applications are active and top)."""
        inventory = await self._inventory(None, auth_db)
        rows = await self._usage.aggregate(period.start, period.end, ("tenant_id", "application_id"), type_ids=type_ids)

        agg_by_tenant: dict[int, UsageAgg] = {}
        agg_by_app: dict[int, UsageAgg] = {}        # current applications only
        for (tenant, app_id), agg in rows.items():
            if tenant is None:
                continue
            _add(agg_by_tenant.setdefault(int(tenant), UsageAgg()), agg)
            if app_id in inventory.tenant_by_app:
                _add(agg_by_app.setdefault(app_id, UsageAgg()), agg)
        active_apps = {app_id for app_id, agg in agg_by_app.items() if agg.requests > 0}
        # An application with requests counts even if its clock says it's newer.
        eligible_apps = inventory.created_before(_created_cutoff(period)) | active_apps

        apps_by_tenant: dict[int, set[int]] = {}
        for app_id, tenant in inventory.tenant_by_app.items():
            apps_by_tenant.setdefault(int(tenant), set()).add(app_id)
        everything = self._total(agg_by_tenant)
        all_requests = everything.requests

        by_tenant = {}
        for tenant in apps_by_tenant.keys() | agg_by_tenant.keys():
            apps = apps_by_tenant.get(tenant, set())
            by_tenant[tenant] = self._institution_applications(
                apps, apps & active_apps, apps & eligible_apps, agg_by_tenant.get(tenant, UsageAgg()), all_requests,
            )

        overall = self._institution_applications(
            set(inventory.tenant_by_app), active_apps, eligible_apps, everything, all_requests,
        )
        institution_count = await self._institution_count(auth_db)
        applications = await self._application_rows(
            inventory, agg_by_app, all_requests, _created_cutoff(period), auth_db,
        )
        return InstitutionFigures(
            by_tenant=by_tenant,
            overall=AllInstitutionsApplications(
                **overall.model_dump(),
                institutionCount=institution_count,
                institutionsWithApplications=len(apps_by_tenant),
            ),
            top_applications=self._top_applications(applications),
            applications=applications,
            all_requests=all_requests,
        )

    # ── Applications table ────────────────────────────────────────────────────

    async def application_rows(
        self, tenant_id: Optional[str], period: UsagePeriod, auth_db: Optional[AsyncSession],
    ) -> ApplicationRows:
        """Request figures per current application, for /usage-applications."""
        pk = tenant_pk(tenant_id)
        inventory = await self._inventory(tenant_id, auth_db)
        by_app: dict[int, UsageAgg] = {}
        total_requests = 0
        if inventory.tenant_by_app:
            rows = await self._usage.aggregate(period.start, period.end, ("application_id",), tenant_id=pk)
            # deleted applications aren't listed, but their requests count in
            # the total, so % of total matches the drill-down's % of
            # institution requests
            by_app = {app_id: agg for (app_id,), agg in rows.items() if app_id in inventory.tenant_by_app}
            total_requests = await self._institution_requests((period.start, period.end), pk)

        created_before = inventory.created_before(_created_cutoff(period))
        result = {}
        for app_id in inventory.tenant_by_app:
            agg = by_app.get(app_id, UsageAgg())
            result[app_id] = ApplicationRequests(
                requests=CountPercent(count=agg.requests, percentage=_pct(agg.requests, total_requests)),
                successful=CountPercent(count=agg.successful, percentage=_pct(agg.successful, agg.requests)),
                failed=CountPercent(count=agg.failed, percentage=_pct(agg.failed, agg.requests)),
                fallback=FallbackCount(count=agg.fallback, rate=_pct(agg.fallback, agg.requests)),
                createdAfterPeriod=app_id not in created_before and agg.requests == 0,
            )
        return ApplicationRows(by_app=result, tenant_by_app=inventory.tenant_by_app, total_requests=total_requests)

    # ── Application drill-down ────────────────────────────────────────────────

    async def _by_key(
        self, span: tuple[datetime, datetime], pk: Optional[int], application_id: int,
    ) -> dict[Optional[int], UsageAgg]:
        rows = await self._usage.aggregate(*span, ("api_key_id",), tenant_id=pk, application_id=application_id)
        return {key: agg for (key,), agg in rows.items()}

    async def _institution_requests(self, span: tuple[datetime, datetime], pk: Optional[int]) -> int:
        rows = await self._usage.aggregate(*span, (), tenant_id=pk)
        return rows.get((), UsageAgg()).requests

    @staticmethod
    def _total(by_key: dict[Optional[int], UsageAgg]) -> UsageAgg:
        total = UsageAgg()
        for agg in by_key.values():
            _add(total, agg)
        return total

    async def application_performance(
        self,
        tenant_id: str,
        application_id: int,
        current_keys: set[int],
        period: UsagePeriod,
    ) -> tuple[ApplicationRequestPerformance, dict[int, KeyRequests]]:
        """(the drill-down's Request Performance KPIs, requests per API key)
        for one application of the institution. current_keys: the
        application's current API keys, for Active API Keys."""
        pk = tenant_pk(tenant_id)
        whole = (period.start, period.end)
        by_key = await self._by_key(whole, pk, application_id)
        cur = self._total(by_key)
        active = {key for key, agg in by_key.items() if agg.requests > 0 and key in current_keys}
        institution = await self._institution_requests(whole, pk)
        performance = ApplicationRequestPerformance(
            institutionRequests=institution,
            totalRequests=CountPercent(count=cur.requests, percentage=_pct(cur.requests, institution)),
            successful=CountPercent(count=cur.successful, percentage=_pct(cur.successful, cur.requests)),
            failed=CountPercent(count=cur.failed, percentage=_pct(cur.failed, cur.requests)),
            activeApiKeys=ActiveCount(
                count=len(active), outOf=len(current_keys), percentage=_pct(len(active), len(current_keys)),
            ),
            fallback=FallbackCount(count=cur.fallback, rate=_pct(cur.fallback, cur.requests)),
        )
        keys = {
            key: KeyRequests(
                requests=CountPercent(count=agg.requests, percentage=_pct(agg.requests, cur.requests)),
                successful=CountPercent(count=agg.successful, percentage=_pct(agg.successful, agg.requests)),
                failed=CountPercent(count=agg.failed, percentage=_pct(agg.failed, agg.requests)),
            )
            for key, agg in by_key.items() if key is not None
        }
        return performance, keys

    # ── Applications with Requests chart ──────────────────────────────────────

    async def _sub_day_buckets(
        self, window: AbsoluteRange, step_secs: int, n_buckets: int, pk: Optional[int], filters: dict,
    ) -> list[set[tuple[int, Optional[int]]]]:
        """(application, API key) pairs with requests per hourly bar, from usage_events."""
        buckets: list[set[tuple[int, Optional[int]]]] = [set() for _ in range(n_buckets)]
        found = await self._usage.activity_buckets(window.start, window.end, step_secs, tenant_id=pk, **filters)
        for index, pairs in found.items():
            if 0 <= index < n_buckets:
                buckets[index] |= pairs
        return buckets

    async def _day_buckets(
        self, window: AbsoluteRange, step_secs: int, n_buckets: int, pk: Optional[int], filters: dict,
    ) -> list[set[tuple[int, Optional[int]]]]:
        """The same per daily or weekly bar, from IST days: each day goes to
        the bar holding its IST midnight."""
        buckets: list[set[tuple[int, Optional[int]]]] = [set() for _ in range(n_buckets)]
        by_day = await self._usage.aggregate(
            window.start, window.end, ("day", "application_id", "api_key_id"), tenant_id=pk, **filters,
        )
        for (day, app_id, key_id), agg in by_day.items():
            if agg.requests > 0 and app_id is not None:
                offset = (datetime.combine(day, time(), tzinfo=IST) - window.start).total_seconds()
                buckets[min(n_buckets - 1, max(0, int(offset // step_secs)))].add((app_id, key_id))
        return buckets

    async def activity_chart(
        self,
        tenant_id: Optional[str],
        period: UsagePeriod,
        auth_db: Optional[AsyncSession],
        type_ids: Optional[list[int]] = None,
        application_id: Optional[int] = None,
    ) -> Graph:
        """Applications and current API keys with at least one request per
        bar: by hour for a range of up to a day, by day up to 31 days, by
        week beyond (as request_volume); each point at its bar's start, the last bar partial when
        the range isn't whole steps. Empty bars are 0. type_ids and
        application_id narrow it as they narrow the rest of the overview."""
        pk = tenant_pk(tenant_id)
        window = period.absolute_range
        step, step_secs, n_full, tail = _activity_buckets(window)
        n_buckets = n_full + (1 if tail else 0)

        filters = {"type_ids": type_ids, "application_id": application_id}
        inventory = await self._inventory(tenant_id, auth_db)
        if not inventory.tenant_by_app:
            pairs_by_bucket: list[set[tuple[int, Optional[int]]]] = [set() for _ in range(n_buckets)]
        elif step_secs < _DAY_SECONDS:
            pairs_by_bucket = await self._sub_day_buckets(window, step_secs, n_buckets, pk, filters)
        else:
            pairs_by_bucket = await self._day_buckets(window, step_secs, n_buckets, pk, filters)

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


# The Applications table's sort columns: the row's value to sort by. None (a
# rate with nothing to divide by: no requests) sorts last either way.
SORT_KEYS: dict[str, Callable[[Any], Any]] = {
    "periodSpend": lambda item: item.periodSpend.amount,
    "name": lambda item: item.name.lower(),
    "requests": lambda item: item.requests.count,
    "successRate": lambda item: item.successful.percentage if item.requests.count else None,
    "fallback": lambda item: item.fallback.count,
    "fallbackRate": lambda item: item.fallback.rate if item.requests.count else None,
}

# The All Institutions applications table's sort columns: SORT_KEYS without
# spend (the table has none) and with the institution's name.
ALL_INSTITUTIONS_SORT_KEYS: dict[str, Callable[[Any], Any]] = {
    **{key: value for key, value in SORT_KEYS.items() if key != "periodSpend"},
    "institution": lambda item: item.tenantName.lower(),
}


def sort_rows(items: list, key: Callable[[Any], Any], descending: bool) -> list:
    """Sorted by ``key``, rows without a value (None) last either way, ties
    by name then application id."""
    by_name = sorted(items, key=lambda i: (i.name.lower(), i.applicationId))
    valued = [i for i in by_name if key(i) is not None]
    valued.sort(key=key, reverse=descending)
    return valued + [i for i in by_name if key(i) is None]


def search_show_sort(
    rows: list[AllInstitutionsApplicationRow], search: Optional[str], show: str, sort_by: str, sort_order: str,
) -> list[AllInstitutionsApplicationRow]:
    """The All Institutions applications table's rows: search (application
    or institution name, ignoring case), the Show filter, then sorted."""
    needle = (search or "").strip().lower()
    matching = [
        r for r in rows
        if SHOW_FILTERS[show](r) and (needle in r.name.lower() or needle in r.tenantName.lower())
    ]
    return sort_rows(matching, ALL_INSTITUTIONS_SORT_KEYS[sort_by], sort_order == "desc")
