"""Application-level usage for the Usage Dashboard's Applications and Budget tabs.

Two kinds of spend, side by side:
- all-time: budget_usage, keyed by api_key_id only, with no time dimension;
- the selected period (periodSpend, Spending Activity): usage_events or
  daily_usage (see period_usage.period_sources).
Identity/allocation (tenants/applications/api_key) lives in auth-service, read
here via the auth_db cross-DB session — same pattern as
UsageService._resolve_tenant_names.
"""
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import EntityNotFoundError
from app.repositories.pay_per_use.application_usage_repository import (
    ApplicationUsageRepository,
    Granularity,
)
from app.schemas.pay_per_use.application_usage import (
    ApiKeyUsageItem,
    ApplicationUsageDetailResponse,
    ApplicationUsageListItem,
    ApplicationUsageListResponse,
    ApplicationUsageSummaryResponse,
    BudgetFigures,
    HighestDay,
    KeyAllocation,
    MoneyPercent,
    SpendActivityResponse,
    SpendBucket,
)
from app.services.pay_per_use.budget_status import classify_budget, get_nearing_exhaustion_pct
from app.utils.rounding import round_parts
from app.utils.usage_period import UsagePeriod, ist_midnight, iso_ist

_CENT = Decimal("0.01")
_TENTH = Decimal("0.1")
_HOUR = timedelta(hours=1)
_DAY = timedelta(days=1)
_MAX_DAY_BUCKETS = 31


def _pct(amount: Decimal, denominator: Decimal) -> float:
    if not denominator:
        return 0.0
    return float(amount / denominator * 100)


def _money_percent(amount: Decimal, denominator: Decimal) -> MoneyPercent:
    return MoneyPercent(amount=float(amount), percentage=_pct(amount, denominator))


def _money(amount: Decimal) -> float:
    return float(Decimal(amount).quantize(_CENT, ROUND_HALF_UP))


def _budget_figures(spent: Decimal, limit: Optional[Decimal], nearing_pct: int) -> BudgetFigures:
    """Spend against a budget. No budget (NULL) leaves allocated, remaining and
    the percentages null; a 0 budget has no percentages. remainingPct is
    100 − usedPct, so the two always add up to 100.0."""
    used_pct = remaining_pct = None
    if limit is not None and limit > 0:
        used = (spent / limit * 100).quantize(_TENTH, ROUND_HALF_UP)
        used_pct, remaining_pct = float(used), float(100 - used)
    return BudgetFigures(
        allocated=None if limit is None else _money(limit),
        spent=_money(spent),
        remaining=None if limit is None else _money(limit - spent),
        usedPct=used_pct,
        remainingPct=remaining_pct,
        status=classify_budget(spent, limit, nearing_pct),
    )


def _granularity(period: UsagePeriod) -> Granularity:
    if period.key in ("today", "yesterday"):
        return "hour"
    return "day" if period.days <= _MAX_DAY_BUCKETS else "week"


def _bucket_bounds(period: UsagePeriod, granularity: Granularity) -> list[tuple[datetime, datetime]]:
    """Contiguous [start, end) buckets covering the period; the last one ends
    at period.end (now, for a period running up to today)."""
    if granularity == "hour":
        starts = [period.start + i * _HOUR for i in range(-(-(period.end - period.start) // _HOUR))]
    else:
        step = 1 if granularity == "day" else 7
        starts = [ist_midnight(period.from_date + d * _DAY) for d in range(0, period.days, step)]
    return list(zip(starts, starts[1:] + [period.end]))


def _previous_period(period: UsagePeriod) -> UsagePeriod:
    """``today``: yesterday up to the same clock time. Otherwise the
    ``period.days`` whole IST days before the period (daily_usage)."""
    if period.key == "today":
        return replace(
            period, from_date=period.from_date - _DAY, to_date=period.to_date - _DAY,
            start=period.start - _DAY, end=period.end - _DAY,
        )
    first = period.from_date - period.days * _DAY
    return UsagePeriod("custom", first, period.from_date - _DAY, ist_midnight(first), period.start)


def _mask_key(api_key: str) -> str:
    """First 4 and last 4 characters, as auth-service's mask_api_key shows
    keys on API Key Management, e.g. ab12******gh78."""
    if not api_key or len(api_key) <= 8:
        return api_key or ""
    return f"{api_key[:4]}{'*' * 6}{api_key[-4:]}"


def _to_tenant_pk(tenant_id: str) -> Optional[int]:
    """tenants.id/applications.tenant_id are Integer columns; asyncpg (unlike
    psycopg2) won't coerce a string bind param, so this must be cast before
    binding — same guard _resolve_tenant_names uses (.isdigit())."""
    return int(tenant_id) if tenant_id and tenant_id.isdigit() else None


class ApplicationUsageService:
    def __init__(self, repo: ApplicationUsageRepository, db: AsyncSession) -> None:
        self._repo = repo
        self._db = db

    @staticmethod
    async def _load_tenant_budget(tenant_id: str, auth_db: Optional[AsyncSession]) -> Decimal:
        # auth_db is None only when the feature/dependency isn't configured — a
        # legitimate degrade-to-zero case. A query that raises once auth_db exists
        # is a real failure (connection drop, aborted transaction) and must NOT be
        # swallowed here: unlike _resolve_tenant_names (which degrades a display
        # name to an ID — harmless), swallowing this would silently turn real
        # money into a false zero. Let it propagate; the global exception handler
        # turns it into a proper 500 instead of a misleading 200/404.
        tenant_pk = _to_tenant_pk(tenant_id)
        if not auth_db or tenant_pk is None:
            return Decimal("0")
        result = await auth_db.execute(
            text("SELECT allocated_budget FROM tenants WHERE id = :tenant_id"),
            {"tenant_id": tenant_pk},
        )
        row = result.first()
        return row[0] if row and row[0] is not None else Decimal("0")

    @staticmethod
    async def _load_tenant_applications(
        tenant_id: str, auth_db: Optional[AsyncSession]
    ) -> list[dict]:
        # See _load_tenant_budget: only "not configured" degrades gracefully here;
        # a real query failure must propagate, not be reported as "zero applications".
        tenant_pk = _to_tenant_pk(tenant_id)
        if not auth_db or tenant_pk is None:
            return []
        result = await auth_db.execute(
            text(
                "SELECT id, name, domain, allocated_percentage, allocated_budget, status "
                "FROM applications WHERE tenant_id = :tenant_id"
            ),
            {"tenant_id": tenant_pk},
        )
        return [dict(row._mapping) for row in result.all()]

    @staticmethod
    async def _load_application_api_keys(
        application_ids: list[int], auth_db: Optional[AsyncSession]
    ) -> list[dict]:
        # See _load_tenant_budget: only "not configured"/"nothing to look up"
        # degrades gracefully here; a real query failure must propagate.
        if not auth_db or not application_ids:
            return []
        result = await auth_db.execute(
            text(
                "SELECT id, application_id, key_name, api_key, allocated_percentage, "
                "allocated_budget, is_active FROM api_key WHERE application_id = ANY(:app_ids)"
            ),
            {"app_ids": application_ids},
        )
        return [dict(row._mapping) for row in result.all()]

    async def _spend_by_application(
        self, applications: list[dict], auth_db: Optional[AsyncSession], period: UsagePeriod,
    ) -> tuple[dict[int, Decimal], dict[int, Decimal], dict[int, list[dict]]]:
        """(all-time spend per application_id, spend in ``period`` per
        application_id, api_keys per application_id). Each key dict also
        carries its own "_spend" (all-time) and "_period_spend"."""
        app_ids = [app["id"] for app in applications]
        api_keys = await self._load_application_api_keys(app_ids, auth_db)
        key_ids = [k["id"] for k in api_keys]
        spend_by_key = await self._repo.get_spend_by_api_key_ids(key_ids)
        period_spend_by_key = await self._repo.get_period_spend_by_api_key_ids(period, key_ids)

        keys_by_app: dict[int, list[dict]] = {app_id: [] for app_id in app_ids}
        spend_by_app: dict[int, Decimal] = {app_id: Decimal("0") for app_id in app_ids}
        period_spend_by_app: dict[int, Decimal] = {app_id: Decimal("0") for app_id in app_ids}
        for key in api_keys:
            key["_spend"] = spend_by_key.get(key["id"], Decimal("0"))
            key["_period_spend"] = period_spend_by_key.get(key["id"], Decimal("0"))
            keys_by_app[key["application_id"]].append(key)
            spend_by_app[key["application_id"]] += key["_spend"]
            period_spend_by_app[key["application_id"]] += key["_period_spend"]
        return spend_by_app, period_spend_by_app, keys_by_app

    async def get_summary(
        self, tenant_id: str, period: UsagePeriod, auth_db: Optional[AsyncSession]
    ) -> ApplicationUsageSummaryResponse:
        tenant_budget = await self._load_tenant_budget(tenant_id, auth_db)
        applications = await self._load_tenant_applications(tenant_id, auth_db)
        spend_by_app, period_spend_by_app, _ = await self._spend_by_application(
            applications, auth_db, period
        )

        allocated_amount = sum(
            (app["allocated_budget"] or Decimal("0")) for app in applications
        ) or Decimal("0")
        spend_amount = sum(spend_by_app.values(), Decimal("0"))
        remaining_amount = allocated_amount - spend_amount
        period_spend = sum(period_spend_by_app.values(), Decimal("0"))

        return ApplicationUsageSummaryResponse(
            period=period.to_schema(await self._repo.get_usage_data_from(period)),
            totalApplications=len(applications),
            allocatedBudget=_money_percent(allocated_amount, tenant_budget),
            spendBudget=_money_percent(spend_amount, tenant_budget),
            remainingBudget=_money_percent(remaining_amount, tenant_budget),
            periodSpend=_money_percent(period_spend, tenant_budget),
            billingPeriod="lifetime",
        )

    async def get_application_list(
        self,
        tenant_id: str,
        period: UsagePeriod,
        auth_db: Optional[AsyncSession],
        sort_order: str = "desc",
        limit: int = 100,
        offset: int = 0,
    ) -> ApplicationUsageListResponse:
        """Sorted by spend in the period (application id as the tie-break,
        so pages stay stable), then paginated."""
        tenant_budget = await self._load_tenant_budget(tenant_id, auth_db)
        applications = await self._load_tenant_applications(tenant_id, auth_db)
        spend_by_app, period_spend_by_app, _ = await self._spend_by_application(
            applications, auth_db, period
        )

        items = []
        for app in applications:
            allocated_amount = app["allocated_budget"] or Decimal("0")
            spend_amount = spend_by_app.get(app["id"], Decimal("0"))
            remaining_amount = allocated_amount - spend_amount
            items.append(
                ApplicationUsageListItem(
                    applicationId=app["id"],
                    name=app["name"],
                    domain=app["domain"],
                    allocatedBudget=_money_percent(allocated_amount, tenant_budget),
                    spendBudget=_money_percent(spend_amount, allocated_amount),
                    remainingBudget=_money_percent(remaining_amount, allocated_amount),
                    periodSpend=_money_percent(
                        period_spend_by_app.get(app["id"], Decimal("0")), allocated_amount
                    ),
                )
            )

        items.sort(
            key=lambda i: (i.periodSpend.amount, i.applicationId),
            reverse=(sort_order == "desc"),
        )
        total = len(items)
        return ApplicationUsageListResponse(
            period=period.to_schema(await self._repo.get_usage_data_from(period)), data=items[offset : offset + limit], total=total,
        )

    async def _load_application(
        self, tenant_id: str, application_id: int, auth_db: Optional[AsyncSession]
    ) -> dict:
        applications = await self._load_tenant_applications(tenant_id, auth_db)
        application = next((a for a in applications if a["id"] == application_id), None)
        if application is None:
            raise EntityNotFoundError(f"Application {application_id}")
        return application

    async def get_application_detail(
        self,
        application_id: int,
        tenant_id: str,
        period: UsagePeriod,
        auth_db: Optional[AsyncSession],
    ) -> ApplicationUsageDetailResponse:
        """Lifetime budget figures for the application and each of its API
        keys (revoked ones included), and each key's spend in ``period``."""
        application = await self._load_application(tenant_id, application_id, auth_db)
        spend_by_app, _, keys_by_app = await self._spend_by_application(
            [application], auth_db, period
        )
        nearing_pct = await get_nearing_exhaustion_pct(self._db)
        keys = keys_by_app[application_id]
        allocated = application["allocated_budget"]

        key_allocation = None
        if allocated is not None:
            assigned = sum(
                (k["allocated_budget"] or Decimal("0") for k in keys if k["is_active"]), Decimal("0")
            )
            key_allocation = KeyAllocation(assigned=_money(assigned), unassigned=_money(allocated - assigned))

        return ApplicationUsageDetailResponse(
            period=period.to_schema(await self._repo.get_usage_data_from(period)),
            applicationId=application["id"],
            applicationName=application["name"],
            domain=application["domain"],
            budget=_budget_figures(spend_by_app[application_id], allocated, nearing_pct),
            keyAllocation=key_allocation,
            apiKeys=[
                ApiKeyUsageItem(
                    keyId=k["id"],
                    keyName=k["key_name"],
                    maskedKey=_mask_key(k["api_key"]),
                    isActive=k["is_active"],
                    budget=_budget_figures(k["_spend"], k["allocated_budget"], nearing_pct),
                    periodSpend=_money(k["_period_spend"]),
                )
                for k in keys
            ],
        )

    async def get_spend_activity(
        self,
        tenant_id: str,
        application_id: Optional[int],
        period: UsagePeriod,
        auth_db: Optional[AsyncSession],
    ) -> SpendActivityResponse:
        """Spend in ``period`` by hour, day or week for one application's API
        keys, or every key of the institution when ``application_id`` is None."""
        if application_id is None:
            applications = await self._load_tenant_applications(tenant_id, auth_db)
        else:
            applications = [await self._load_application(tenant_id, application_id, auth_db)]
        keys = await self._load_application_api_keys([a["id"] for a in applications], auth_db)
        key_ids = [k["id"] for k in keys]

        granularity = _granularity(period)
        bounds = _bucket_bounds(period, granularity)
        by_bucket, by_day = await self._repo.get_spend_by_bucket(period, key_ids, granularity)
        spend = [by_bucket.get(i, (Decimal("0"), 0))[0] for i in range(len(bounds))]
        total = sum(spend, Decimal("0"))
        if granularity == "hour":
            by_day = {0: total}
        elif granularity == "day":
            by_day = dict(enumerate(spend))
        previous = sum(
            (await self._repo.get_period_spend_by_api_key_ids(_previous_period(period), key_ids)).values(),
            Decimal("0"),
        )
        highest = None
        if total > 0:
            day, amount = max(by_day.items(), key=lambda kv: (kv[1], -kv[0]))
            highest = HighestDay(date=(period.from_date + day * _DAY).isoformat(), amount=_money(amount))

        return SpendActivityResponse(
            period=period.to_schema(await self._repo.get_usage_data_from(period)),
            granularity=granularity,
            total=_money(total),
            previousTotal=_money(previous),
            changePct=float(((total - previous) / previous * 100).quantize(_TENTH, ROUND_HALF_UP))
            if previous else None,
            averagePerDay=_money(total / period.days),
            highestDay=highest,
            apiKeysTotal=len(key_ids),
            buckets=[
                SpendBucket(
                    start=iso_ist(b_start), end=iso_ist(b_end), spend=float(amount),
                    apiKeysSpending=by_bucket.get(i, (Decimal("0"), 0))[1],
                )
                for i, ((b_start, b_end), amount) in enumerate(zip(bounds, round_parts(spend, total)))
            ],
        )
