"""Application-level usage for the Usage Dashboard's Applications tab.

Budget and spend, next to requests (ApplicationActivityService) when the
route passes one. One institution, or with no tenant id (Admin only) all of
them: the institution budget is then every institution's.

Two kinds of spend, side by side:
- all-time (spendBudget/remainingBudget): budget_usage, keyed by api_key_id
  only, with no time dimension — so billingPeriod is always "lifetime";
- the selected period (periodSpend): usage_events or daily_usage (see
  period_usage.period_sources).
Identity/allocation (tenants/applications/api_key) lives in auth-service, read
here via the auth_db cross-DB session — same pattern as
UsageService._resolve_tenant_names.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import EntityNotFoundError
from app.repositories.pay_per_use.application_usage_repository import (
    ApplicationUsageRepository,
)
from app.services.pay_per_use.spend_activity import build_spend_activity
from app.schemas.pay_per_use.application_usage import (
    ApiKeyUsageItem,
    ApplicationUsageDetailResponse,
    ApplicationUsageListItem,
    ApplicationUsageListResponse,
    ApplicationUsageSummaryResponse,
    ApplicationUsageTotals,
    MoneyPercent,
)
from app.services.pay_per_use.application_activity_service import (
    SHOW_FILTERS,
    SORT_KEYS,
    ApplicationActivityService,
)
from app.services.pay_per_use.budget_status import classify_budget
from app.utils.usage_period import UsagePeriod


def _pct(amount: Decimal, denominator: Decimal) -> float:
    if not denominator:
        return 0.0
    return float(amount / denominator * 100)


def _money_percent(amount: Decimal, denominator: Decimal) -> MoneyPercent:
    return MoneyPercent(amount=float(amount), percentage=_pct(amount, denominator))


def _mask_key(api_key: str) -> str:
    return api_key[-4:] if api_key else ""


@dataclass(frozen=True)
class ApplicationListQuery:
    """The Applications table's search, filters, sorting and page. Search
    matches the application's name, and across all institutions its
    institution's too."""
    search: Optional[str] = None
    show: str = "all"
    sort_by: str = "periodSpend"
    sort_order: str = "desc"
    limit: int = 100
    offset: int = 0


def _is_current(key: dict) -> bool:
    """Neither revoked nor expired."""
    expires = key.get("expires_at")
    return bool(key["is_active"]) and (expires is None or expires > datetime.now(timezone.utc))


def _to_tenant_pk(tenant_id: str) -> Optional[int]:
    """tenants.id/applications.tenant_id are Integer columns; asyncpg (unlike
    psycopg2) won't coerce a string bind param, so this must be cast before
    binding — same guard _resolve_tenant_names uses (.isdigit())."""
    return int(tenant_id) if tenant_id and tenant_id.isdigit() else None


class ApplicationUsageService:
    def __init__(
        self, repo: ApplicationUsageRepository, activity: Optional[ApplicationActivityService] = None,
    ) -> None:
        self._repo = repo
        self._activity = activity

    @staticmethod
    async def _load_tenant_budget(tenant_id: str, auth_db: Optional[AsyncSession]) -> Decimal:
        # auth_db is None only when the feature/dependency isn't configured — a
        # legitimate degrade-to-zero case. A query that raises once auth_db exists
        # is a real failure (connection drop, aborted transaction) and must NOT be
        # swallowed here: unlike _resolve_tenant_names (which degrades a display
        # name to an ID — harmless), swallowing this would silently turn real
        # money into a false zero. Let it propagate; the global exception handler
        # turns it into a proper 500 instead of a misleading 200/404.
        if auth_db and tenant_id is None:
            result = await auth_db.execute(text("SELECT SUM(allocated_budget) FROM tenants"))
            row = result.first()
            return row[0] if row and row[0] is not None else Decimal("0")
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
        columns = (
            "SELECT a.id, a.name, a.domain, a.allocated_percentage, a.allocated_budget, a.status, "
            "a.tenant_id, t.organisation FROM applications a LEFT JOIN tenants t ON t.id = a.tenant_id"
        )
        if auth_db and tenant_id is None:
            result = await auth_db.execute(text(columns))
            return [dict(row._mapping) for row in result.all()]
        tenant_pk = _to_tenant_pk(tenant_id)
        if not auth_db or tenant_pk is None:
            return []
        result = await auth_db.execute(text(f"{columns} WHERE a.tenant_id = :tenant_id"), {"tenant_id": tenant_pk})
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
                "allocated_budget, is_active, expires_at FROM api_key WHERE application_id = ANY(:app_ids)"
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

        no_budget_applications = sum(
            1 for app in applications if app["allocated_budget"] is None
        )
        requests = {}
        if self._activity is not None:
            figures = await self._activity.summary(tenant_id, period, auth_db)
            requests = {
                "institutionCount": figures.institution_count,
                "activeApplications": figures.active_applications,
            }
        return ApplicationUsageSummaryResponse(
            period=period.to_schema(await self._repo.get_usage_data_from(period)),
            totalApplications=len(applications),
            noBudgetApplications=no_budget_applications,
            allocatedBudget=_money_percent(allocated_amount, tenant_budget),
            spendBudget=_money_percent(spend_amount, tenant_budget),
            remainingBudget=_money_percent(remaining_amount, tenant_budget),
            periodSpend=_money_percent(period_spend, tenant_budget),
            billingPeriod="lifetime",
            **requests,
        )

    @staticmethod
    def _matches(item: ApplicationUsageListItem, query: ApplicationListQuery, by_institution: bool) -> bool:
        if not SHOW_FILTERS[query.show](item):
            return False
        search = (query.search or "").strip().lower()
        if not search or search in item.name.lower():
            return True
        return by_institution and search in (item.institutionName or "").lower()

    @staticmethod
    def _sorted(items: list[ApplicationUsageListItem], query: ApplicationListQuery) -> list[ApplicationUsageListItem]:
        """Sorted by the column, rows without a value last either way. Spend
        ties break by application id (as before, so pages stay stable),
        other columns' by name then id."""
        key = SORT_KEYS[query.sort_by]
        desc = query.sort_order == "desc"
        if query.sort_by == "periodSpend":
            return sorted(items, key=lambda i: (i.periodSpend.amount, i.applicationId), reverse=desc)
        by_name = sorted(items, key=lambda i: (i.name.lower(), i.applicationId))
        valued = [i for i in by_name if key(i) is not None]
        valued.sort(key=key, reverse=desc)
        return valued + [i for i in by_name if key(i) is None]

    async def get_application_list(
        self,
        tenant_id: Optional[str],
        period: UsagePeriod,
        auth_db: Optional[AsyncSession],
        query: Optional[ApplicationListQuery] = None,
    ) -> ApplicationUsageListResponse:
        """Filtered, sorted (by spend in the period unless asked otherwise),
        then paginated."""
        query = query or ApplicationListQuery()
        tenant_budget = await self._load_tenant_budget(tenant_id, auth_db)
        applications = await self._load_tenant_applications(tenant_id, auth_db)
        spend_by_app, period_spend_by_app, _ = await self._spend_by_application(
            applications, auth_db, period
        )
        rows = await self._activity.application_rows(tenant_id, period, auth_db) if self._activity else None

        items = []
        for app in applications:
            allocated_amount = app["allocated_budget"] or Decimal("0")
            spend_amount = spend_by_app.get(app["id"], Decimal("0"))
            remaining_amount = allocated_amount - spend_amount
            items.append(
                ApplicationUsageListItem(
                    **(rows.by_app[app["id"]].model_dump() if rows and app["id"] in rows.by_app else {}),
                    applicationId=app["id"],
                    name=app["name"],
                    domain=app["domain"],
                    tenantId=app.get("tenant_id"),
                    institutionName=app.get("organisation"),
                    allocatedBudget=_money_percent(allocated_amount, tenant_budget),
                    spendBudget=_money_percent(spend_amount, allocated_amount),
                    remainingBudget=_money_percent(remaining_amount, allocated_amount),
                    periodSpend=_money_percent(
                        period_spend_by_app.get(app["id"], Decimal("0")), allocated_amount
                    ),
                )
            )

        matching = self._sorted([i for i in items if self._matches(i, query, tenant_id is None)], query)
        total = len(matching)
        granularity = period.granularity
        tenant_pk = _to_tenant_pk(tenant_id)
        if tenant_pk is not None:
            buckets = await self._repo.get_application_spend_buckets(period, granularity, tenant_pk)
            previous_buckets = await self._repo.get_application_spend_buckets(
                period.previous_period(), granularity, tenant_pk
            )
            day_buckets = buckets if granularity == "day" else await self._repo.get_application_spend_buckets(
                period, "day", tenant_pk
            )
        else:
            buckets, previous_buckets, day_buckets = [], [], []
        spend_activity = build_spend_activity(
            buckets, previous_buckets, day_buckets, granularity, len(applications), period.days,
            scope="application",
        )
        return ApplicationUsageListResponse(
            period=period.to_schema(await self._repo.get_usage_data_from(period)),
            data=matching[query.offset : query.offset + query.limit],
            total=total,
            spendActivity=spend_activity,
            totalRequests=rows.total_requests if rows else 0,
        )

    async def get_application_detail(
        self,
        application_id: int,
        tenant_id: str,
        period: UsagePeriod,
        auth_db: Optional[AsyncSession],
    ) -> ApplicationUsageDetailResponse:
        tenant_budget = await self._load_tenant_budget(tenant_id, auth_db)
        applications = await self._load_tenant_applications(tenant_id, auth_db)
        application = next((a for a in applications if a["id"] == application_id), None)
        if application is None:
            raise EntityNotFoundError(f"Application {application_id}")

        spend_by_app, period_spend_by_app, keys_by_app = await self._spend_by_application(
            [application], auth_db, period
        )
        allocated_amount = application["allocated_budget"] or Decimal("0")
        spend_amount = spend_by_app.get(application_id, Decimal("0"))
        remaining_amount = allocated_amount - spend_amount
        period_spend = period_spend_by_app.get(application_id, Decimal("0"))
        keys = keys_by_app.get(application_id, [])
        nearing_pct = await self._repo.get_nearing_exhaustion_pct()
        performance, key_requests = None, {}
        if self._activity is not None:
            performance, key_requests = await self._activity.application_performance(
                tenant_id, application_id, {k["id"] for k in keys if _is_current(k)}, period,
            )

        app_keys = keys_by_app.get(application_id, [])
        no_budget_api_keys = sum(1 for key in app_keys if key["allocated_budget"] is None)

        api_key_items = []
        for key in app_keys:
            key_allocated = key["allocated_budget"] or Decimal("0")
            key_spend = key["_spend"]
            key_remaining = key_allocated - key_spend
            requests = key_requests.get(key["id"])
            api_key_items.append(
                ApiKeyUsageItem(
                    **(vars(requests) if requests else {}),
                    keyId=key["id"],
                    keyName=key["key_name"],
                    maskedKey=_mask_key(key["api_key"]),
                    isActive=key["is_active"],
                    isCurrent=_is_current(key),
                    budgetStatus=classify_budget(key_spend, key["allocated_budget"], nearing_pct),
                    # % of the parent application's total budget assigned to this key,
                    # not the institution's — matches api_key.allocated_percentage
                    # (api_key_service.py:547: allocated_budget = application.allocated_budget
                    # * allocated_percentage / 100).
                    allocatedBudget=_money_percent(key_allocated, allocated_amount),
                    spendBudget=_money_percent(key_spend, key_allocated),
                    remainingBudget=_money_percent(key_remaining, key_allocated),
                    periodSpend=_money_percent(key["_period_spend"], key_allocated),
                )
            )

        granularity = period.granularity
        tenant_pk = _to_tenant_pk(tenant_id)
        if tenant_pk is not None:
            buckets = await self._repo.get_api_key_spend_buckets(
                period, granularity, tenant_pk, application_id
            )
            previous_buckets = await self._repo.get_api_key_spend_buckets(
                period.previous_period(), granularity, tenant_pk, application_id
            )
            day_buckets = buckets if granularity == "day" else await self._repo.get_api_key_spend_buckets(
                period, "day", tenant_pk, application_id
            )
        else:
            buckets, previous_buckets, day_buckets = [], [], []
        spend_activity = build_spend_activity(
            buckets, previous_buckets, day_buckets, granularity, len(app_keys), period.days,
            scope="api_key",
        )

        return ApplicationUsageDetailResponse(
            period=period.to_schema(await self._repo.get_usage_data_from(period)),
            applicationId=application["id"],
            applicationName=application["name"],
            domain=application["domain"],
            allocatedBudget=_money_percent(allocated_amount, tenant_budget),
            spendBudget=_money_percent(spend_amount, allocated_amount),
            remainingBudget=_money_percent(remaining_amount, allocated_amount),
            periodSpend=_money_percent(period_spend, allocated_amount),
            apiKeys=api_key_items,
            totalApiKeys=len(app_keys),
            noBudgetApiKeys=no_budget_api_keys,
            totals=ApplicationUsageTotals(
                allocatedBudget=float(allocated_amount),
                spendBudget=float(spend_amount),
                remainingBudget=float(remaining_amount),
                periodSpend=float(period_spend),
            ),
            spendActivity=spend_activity,
            requestPerformance=performance,
        )
