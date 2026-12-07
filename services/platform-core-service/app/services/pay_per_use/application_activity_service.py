"""Requests by application and API key for the Usage Dashboard's
Applications tab, for one institution or, with no tenant id, all of them.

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
within their totals.

The previous period is the same span shifted back by the period's length, as
the Overview's request total does: None when request rows don't cover it, and
both spans cut to whole days when the previous one ends partway through a day
whose usage_events rows were dropped (see UsageEventsMeteringService.request_total).

The Applications with Requests chart buckets the period as the Overview's
request-volume chart does (UsageEventsMeteringService.request_volume_chart):
hourly bars from usage_events, daily and weekly ones from IST days (daily_usage
where it has them). A weekly bar counts an application once however many of
its days it had requests on.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.pay_per_use.metering_usage import MeteringUsageRepository, UsageAgg
from app.schemas.pay_per_use.application_activity import (
    ActiveCount,
    ActivityChartPoint,
    ApplicationActivityChartResponse,
    ApplicationActivityItem,
    ApplicationActivityListResponse,
    ApplicationActivitySummaryResponse,
    ApplicationsWithoutApiKeys,
    CountPercent,
    FallbackCount,
    TotalApiKeys,
)
from app.services.metering_service import _range_chart_buckets, _step_seconds
from app.utils.usage_period import IST, UsagePeriod, ist_midnight

_DAY_SECONDS = 86_400

# An API key is current while it is neither revoked nor expired.
CURRENT_KEY = "k.is_active AND (k.expires_at IS NULL OR k.expires_at > now())"


# The table's Show filter: which applications to list.
SHOW_FILTERS = ("all", "active", "no_requests", "without_api_keys", "with_failures")
# The table's sort columns: the row's value to sort by.
SORT_KEYS = {
    "name": lambda item: item.applicationName.lower(),
    "institution": lambda item: (item.institutionName or "").lower(),
    "totalApiKeys": lambda item: item.totalApiKeys,
    "activeApiKeys": lambda item: item.activeApiKeys.count,
    "requests": lambda item: item.requests.count,
    "successful": lambda item: item.successful.count,
    "failed": lambda item: item.failed.count,
    "fallback": lambda item: item.fallback.count,
}


def _pct(part: int, whole: int) -> float:
    return part / whole * 100 if whole else 0.0


def _tenant_pk(tenant_id: Optional[str]) -> Optional[int]:
    """applications.tenant_id and usage_events/daily_usage.tenant_id are
    integers; asyncpg won't coerce a string bind param."""
    return int(tenant_id) if tenant_id and tenant_id.isdigit() else None


@dataclass
class _Inventory:
    """Current applications and API keys in scope."""
    tenant_by_app: dict[int, int]       # application id -> tenant id
    app_by_key: dict[int, int]          # current API key id -> application id

    @property
    def apps_with_keys(self) -> set[int]:
        return set(self.app_by_key.values())


@dataclass
class _Active:
    """Current applications and API keys with requests in a span."""
    apps: set[int]
    keys: set[int]


class ApplicationActivityService:
    def __init__(self, usage: MeteringUsageRepository) -> None:
        self._usage = usage

    @staticmethod
    async def _inventory(tenant_id: Optional[str], auth_db: Optional[AsyncSession]) -> _Inventory:
        """Current applications and API keys, for one institution or all.
        Empty when auth_db isn't configured or tenant_id isn't an id; a query
        that fails once auth_db exists propagates (see ApplicationUsageService)."""
        tenant_pk = _tenant_pk(tenant_id)
        if auth_db is None or (tenant_id is not None and tenant_pk is None):
            return _Inventory({}, {})
        scope = " WHERE a.tenant_id = :tenant_id" if tenant_pk is not None else ""
        params = {"tenant_id": tenant_pk} if tenant_pk is not None else {}
        apps = await auth_db.execute(text(f"SELECT a.id, a.tenant_id FROM applications a{scope}"), params)
        keys = await auth_db.execute(
            text(
                "SELECT k.id, k.application_id FROM api_key k"
                f" JOIN applications a ON a.id = k.application_id{scope}"
                f"{' AND' if scope else ' WHERE'} {CURRENT_KEY}"
            ),
            params,
        )
        return _Inventory(
            tenant_by_app={row.id: row.tenant_id for row in apps.all()},
            app_by_key={row.id: row.application_id for row in keys.all()},
        )

    async def _active(
        self, start: datetime, end: datetime, tenant_pk: Optional[int], inventory: _Inventory,
    ) -> _Active:
        if not inventory.tenant_by_app:
            return _Active(set(), set())    # nothing could count: skip the usage query
        rows = await self._usage.aggregate(start, end, ("application_id", "api_key_id"), tenant_id=tenant_pk)
        apps: set[int] = set()
        keys: set[int] = set()
        for (app_id, key_id), agg in rows.items():
            if agg.requests <= 0:
                continue
            if app_id in inventory.tenant_by_app:
                apps.add(app_id)
            if key_id in inventory.app_by_key:
                keys.add(key_id)
        return _Active(apps, keys)

    async def _previous(
        self, period: UsagePeriod, current: _Active, tenant_pk: Optional[int], inventory: _Inventory,
    ) -> tuple[Optional[_Active], Optional[_Active]]:
        """(previous span's actives, what they're compared with): the current
        actives, or both spans cut to whole days when the previous one ends
        partway through a dropped day. (None, None) when there's nothing to
        compare with."""
        shift = timedelta(seconds=period.absolute_range.previous_shift_seconds)
        prev_start, prev_end = period.start - shift, period.end - shift
        compared: Optional[_Active] = current
        if await self._usage.ends_mid_dropped_day(prev_end):
            prev_end = ist_midnight(prev_end.astimezone(IST).date())
            if prev_end <= prev_start:
                return None, None
            compared = await self._active(period.start, prev_end + shift, tenant_pk, inventory)
        if await self._usage.request_rows_from(prev_start, prev_end) != prev_start:
            return None, None
        return await self._active(prev_start, prev_end, tenant_pk, inventory), compared

    @staticmethod
    def _active_count(count: int, total: int, previous: Optional[int], compared: Optional[int]) -> ActiveCount:
        vs_previous = None
        if previous and compared is not None:
            vs_previous = round((compared - previous) / previous * 100, 1)
        return ActiveCount(
            count=count, percentage=_pct(count, total), previousCount=previous, vsPreviousPct=vs_previous,
        )

    async def get_summary(
        self, tenant_id: Optional[str], period: UsagePeriod, auth_db: Optional[AsyncSession],
    ) -> ApplicationActivitySummaryResponse:
        tenant_pk = _tenant_pk(tenant_id)
        inventory = await self._inventory(tenant_id, auth_db)
        current = await self._active(period.start, period.end, tenant_pk, inventory)
        previous, compared = await self._previous(period, current, tenant_pk, inventory)

        total_apps = len(inventory.tenant_by_app)
        total_keys = len(inventory.app_by_key)
        with_keys = inventory.apps_with_keys
        without_keys = [app for app in inventory.tenant_by_app if app not in with_keys]

        return ApplicationActivitySummaryResponse(
            period=period.to_schema(await self._usage.request_rows_from(period.start, period.end)),
            totalApplications=total_apps,
            institutionCount=len(set(inventory.tenant_by_app.values())),
            activeApplications=self._active_count(
                len(current.apps), total_apps,
                len(previous.apps) if previous else None,
                len(compared.apps) if compared else None,
            ),
            applicationsWithoutApiKeys=ApplicationsWithoutApiKeys(
                count=len(without_keys),
                percentage=_pct(len(without_keys), total_apps),
                institutionCount=len({inventory.tenant_by_app[app] for app in without_keys}),
            ),
            totalApiKeys=TotalApiKeys(count=total_keys, applicationsWithApiKeys=len(with_keys)),
            activeApiKeys=self._active_count(
                len(current.keys), total_keys,
                len(previous.keys) if previous else None,
                len(compared.keys) if compared else None,
            ),
        )

    async def get_chart(
        self, tenant_id: Optional[str], period: UsagePeriod, auth_db: Optional[AsyncSession],
    ) -> ApplicationActivityChartResponse:
        tenant_pk = _tenant_pk(tenant_id)
        window = period.absolute_range
        step, n_full, tail = _range_chart_buckets(window)
        step_secs = _step_seconds(step)
        n_buckets = n_full + (1 if tail else 0)

        inventory = await self._inventory(tenant_id, auth_db)
        apps_by_bucket: list[set[int]] = [set() for _ in range(n_buckets)]
        if inventory.tenant_by_app:
            if step_secs < _DAY_SECONDS:
                buckets = await self._usage.application_buckets(
                    window.start, window.end, step_secs, tenant_id=tenant_pk,
                )
                for index, apps in buckets.items():
                    if 0 <= index < n_buckets:
                        apps_by_bucket[index] |= apps
            else:
                by_day = await self._usage.aggregate(
                    window.start, window.end, ("day", "application_id"), tenant_id=tenant_pk,
                )
                for (day, app_id), agg in by_day.items():
                    if agg.requests <= 0 or app_id is None:
                        continue
                    # The bucket holding the day's IST midnight.
                    offset = (datetime.combine(day, time(), tzinfo=IST) - window.start).total_seconds()
                    apps_by_bucket[min(n_buckets - 1, max(0, int(offset // step_secs)))].add(app_id)

        start_ts = int(window.start.timestamp())
        points = [
            ActivityChartPoint(
                ts=start_ts + i * step_secs,
                value=len(apps & inventory.tenant_by_app.keys()),
                partial=bool(tail) and i == n_buckets - 1,
            )
            for i, apps in enumerate(apps_by_bucket)
        ]
        return ApplicationActivityChartResponse(
            period=period.to_schema(await self._usage.request_rows_from(period.start, period.end)),
            step=step,
            points=points,
        )

    @staticmethod
    async def _application_details(tenant_pk: Optional[int], auth_db: AsyncSession) -> dict[int, Any]:
        """{application id: row of name, domain, institution name} in scope."""
        scope = " WHERE a.tenant_id = :tenant_id" if tenant_pk is not None else ""
        params = {"tenant_id": tenant_pk} if tenant_pk is not None else {}
        rows = await auth_db.execute(
            text(
                "SELECT a.id, a.name, a.domain, t.organisation FROM applications a"
                f" LEFT JOIN tenants t ON t.id = a.tenant_id{scope}"
            ),
            params,
        )
        return {row.id: row for row in rows.all()}

    @staticmethod
    def _shown(item: ApplicationActivityItem, show: str) -> bool:
        if show == "active":
            return item.requests.count > 0
        if show == "no_requests":
            return item.requests.count == 0
        if show == "without_api_keys":
            return item.totalApiKeys == 0
        if show == "with_failures":
            return item.failed.count > 0
        return True

    async def get_list(
        self,
        tenant_id: Optional[str],
        period: UsagePeriod,
        auth_db: Optional[AsyncSession],
        *,
        search: Optional[str] = None,
        domain: Optional[str] = None,
        show: str = "all",
        sort_by: str = "requests",
        sort_order: str = "desc",
        limit: int = 100,
        offset: int = 0,
    ) -> ApplicationActivityListResponse:
        tenant_pk = _tenant_pk(tenant_id)
        inventory = await self._inventory(tenant_id, auth_db)
        details = await self._application_details(tenant_pk, auth_db) if inventory.tenant_by_app else {}

        by_app: dict[int, UsageAgg] = {}
        active_keys: set[int] = set()
        if inventory.tenant_by_app:
            rows = await self._usage.aggregate(
                period.start, period.end, ("application_id", "api_key_id"), tenant_id=tenant_pk,
            )
            for (app_id, key_id), agg in rows.items():
                if app_id not in inventory.tenant_by_app:
                    continue        # deleted applications aren't listed
                total = by_app.setdefault(app_id, UsageAgg())
                total.requests += agg.requests
                total.failed += agg.failed
                total.fallback += agg.fallback
                if agg.requests > 0 and key_id in inventory.app_by_key:
                    active_keys.add(key_id)

        keys_by_app: dict[int, int] = {}
        active_by_app: dict[int, int] = {}
        for key_id, app_id in inventory.app_by_key.items():
            keys_by_app[app_id] = keys_by_app.get(app_id, 0) + 1
            if key_id in active_keys:
                active_by_app[app_id] = active_by_app.get(app_id, 0) + 1
        total_requests = sum(agg.requests for agg in by_app.values())

        items = []
        for app_id, tenant in inventory.tenant_by_app.items():
            row = details.get(app_id)
            agg = by_app.get(app_id, UsageAgg())
            keys, active = keys_by_app.get(app_id, 0), active_by_app.get(app_id, 0)
            items.append(ApplicationActivityItem(
                applicationId=app_id,
                applicationName=row.name if row else str(app_id),
                domain=(row.domain or None) if row else None,
                tenantId=tenant,
                institutionName=row.organisation if row else None,
                totalApiKeys=keys,
                activeApiKeys=CountPercent(count=active, percentage=_pct(active, keys)),
                requests=CountPercent(count=agg.requests, percentage=_pct(agg.requests, total_requests)),
                successful=CountPercent(count=agg.successful, percentage=_pct(agg.successful, agg.requests)),
                failed=CountPercent(count=agg.failed, percentage=_pct(agg.failed, agg.requests)),
                fallback=FallbackCount(count=agg.fallback, rate=_pct(agg.fallback, agg.requests)),
            ))
        domains = sorted({item.domain for item in items if item.domain}, key=str.lower)

        needle = (search or "").strip().lower()
        wanted_domain = (domain or "").strip().lower()
        matching = [
            item for item in items
            if self._shown(item, show)
            and (not wanted_domain or (item.domain or "").lower() == wanted_domain)
            and (not needle or needle in item.applicationName.lower()
                 or needle in (item.institutionName or "").lower())
        ]
        # Ties keep a stable order: by name, then id.
        matching.sort(key=lambda item: (item.applicationName.lower(), item.applicationId))
        matching.sort(key=SORT_KEYS[sort_by], reverse=sort_order == "desc")

        return ApplicationActivityListResponse(
            period=period.to_schema(await self._usage.request_rows_from(period.start, period.end)),
            total=len(matching),
            totalRequests=total_requests,
            domains=domains,
            items=matching[offset:offset + limit],
        )
