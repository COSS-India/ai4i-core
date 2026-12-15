"""Collects the Usage Viewer report's figures for one period (AI4IDS-3278).

Only figures the platform tracks are collected. Provider count and
financial-year totals are not tracked, so they are left out.

Availability comes from Prometheus (kube-state-metrics): the
share of the period in which the inference service had at least one Ready
pod (see MeteringService.availability_pct and
USAGE_REPORT_AVAILABILITY_DEPLOYMENTS / _NAMESPACE).

Platform health (average latency, error rate, fallback rate) comes from
request rows through MeteringUsageRepository. The error rate counts server errors and
timeouts (status 500 or above; an empty response returns 200 and isn't
counted), read with its requests from usage_events, which has every day's
status codes; average latency and the fallback rate read usage_events /
daily_usage, the dashboard's period source (the average is additive across
days, total_response_time_ms / response_time_count, so a long period is
still covered once usage_events keeps only its last few days).

Every figure comes from one collect() run, so the email summary and the
attached PDF always agree (a single ReportData feeds both).

Request figures are API-key inference traffic, the population the Usage
Dashboard counts, from Prometheus. Spend in the period comes from
usage_events / daily_usage (the dashboard's period source), which only
starts when usage recording began; allocation, lifetime spend and remaining
budget are current balances (tenants.allocated_budget, budget_usage).
The daily burn rate is the spend in the 24 hours before the period's end,
whatever the period's length: the last IST day from daily_usage for a
whole-day report, usage_events for a sub-day one.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Awaitable, Optional, TypeVar

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.repositories.pay_per_use.metering_usage import MeteringUsageRepository, UsageAgg
from app.repositories.pay_per_use.usage_repository import UsageRepository
from app.services.metering_service import MeteringService
from app.services.pay_per_use.budget_status import BudgetStatus, classify_budget, get_nearing_exhaustion_pct
from app.services.usage_report import formatting as fmt
from app.services.usage_report.period import ReportPeriod
from app.utils.metering_promql_builder import (
    SERVICE_BREAKDOWN_CONFIG,
    AbsoluteRange,
    retention_edge,
)
from app.utils.usage_period import IST, UsagePeriod, ist_midnight

logger = logging.getLogger(__name__)

T = TypeVar("T")

TOP_N = 5
BURN_RATE_WINDOW = timedelta(hours=24)  # daily burn rate: spend over this much time before the period's end


def task_display_name(task: Optional[str]) -> str:
    cfg = SERVICE_BREAKDOWN_CONFIG.get(task or "")
    return cfg["display_name"] if cfg else (task or "Unknown").upper()


def availability_deployments() -> list[str]:
    return [s.strip() for s in settings.usage_report_availability_deployments.split(",") if s.strip()]


def _decimal(value) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value or 0))


@dataclass
class RankedModel:
    name: str
    task: str
    share_pct: float


@dataclass
class RankedInstitution:
    name: str
    share_pct: float
    main_tasks: list[str]


@dataclass
class InstitutionSpend:
    """An institution's spend in the period, and its share (%) of all spend
    in the period."""
    name: str
    spent: Decimal
    share_pct: float


@dataclass
class BudgetSummary:
    """Current balances, across institutions with a budget on file."""
    allocated: Decimal
    spent: Decimal
    remaining: Decimal
    exhausted: int
    nearing_limit: int
    nearing_pct: int   # the Nearing Exhaustion threshold the counts were taken at

    @property
    def used_pct(self) -> Optional[float]:
        return float(self.spent / self.allocated * 100) if self.allocated > 0 else None


@dataclass
class PeriodSpend:
    """Spend recorded in a span of time (the report period, or the burn
    rate's trailing 24 hours). ``since`` is set when usage recording began
    inside the span, so the amount covers only part of it.
    by_tenant: the amount per tenant id."""
    amount: Decimal
    since: Optional[datetime]
    by_tenant: dict[str, Decimal] = field(default_factory=dict)


@dataclass
class PlatformHealth:
    """Platform health in the period, from request rows. The error rate covers
    the whole period. Response time and the fallback flag were recorded from a
    later date (migration ea3961c258e4), so average latency and the fallback
    rate cover only tracked_from to the period's end: tracked_from is None when
    neither was recorded by the end of the period, and later than the period
    start when recording began inside it."""
    requests: int
    server_errors: int
    tracked_from: Optional[datetime] = None
    tracked_requests: int = 0
    fallbacks: int = 0
    avg_latency_ms: Optional[float] = None

    @property
    def error_rate_pct(self) -> Optional[float]:
        return self.server_errors / self.requests * 100 if self.requests else None

    @property
    def fallback_rate_pct(self) -> Optional[float]:
        return self.fallbacks / self.tracked_requests * 100 if self.tracked_requests else None


@dataclass
class ReportData:
    period: ReportPeriod
    generated_at: datetime
    # Platform health (None: request rows not recorded by the period's end, or failed)
    platform_health: Optional[PlatformHealth] = None
    # Availability, % of the period (None: failed / not scraped then, or not retained)
    availability_pct: Optional[float] = None
    prev_availability_pct: Optional[float] = None
    # Requests
    total_requests: Optional[int] = None
    prev_total_requests: Optional[int] = None
    # Model portfolio
    total_models: Optional[int] = None
    models_by_task: dict[str, int] = field(default_factory=dict)
    active_models: Optional[int] = None
    top_models: list[RankedModel] = field(default_factory=list)
    # Adoption
    total_institutions: Optional[int] = None
    new_institutions: Optional[int] = None
    active_institutions: Optional[int] = None
    prev_active_institutions: Optional[int] = None
    dormant_institutions: Optional[int] = None
    total_applications: Optional[int] = None
    active_applications: Optional[int] = None
    requests_by_task: list[tuple[str, int]] = field(default_factory=list)
    top_institutions: list[RankedInstitution] = field(default_factory=list)
    # Budget
    budget: Optional[BudgetSummary] = None
    period_spend: Optional[PeriodSpend] = None
    trailing_spend: Optional[PeriodSpend] = None  # the 24 hours before the period's end: the daily burn rate
    top_by_spend: list[InstitutionSpend] = field(default_factory=list)  # ranked by spend in the period
    # Names of figures that failed to load (logged; shown as unavailable)
    failed: list[str] = field(default_factory=list)

    @property
    def days(self) -> Optional[int]:
        """Whole days in the period; None for a sub-day period."""
        return self.period.day_count

    @property
    def requests_change_pct(self) -> Optional[float]:
        if self.total_requests is None or not self.prev_total_requests:
            return None
        return (self.total_requests - self.prev_total_requests) / self.prev_total_requests * 100

    @property
    def availability_change(self) -> Optional[float]:
        """Change from the previous period in percentage points, between the
        two figures as shown (two decimals, see formatting.availability), so
        the change always matches the values a reader can compare."""
        if self.availability_pct is None or self.prev_availability_pct is None:
            return None
        return round(fmt.shown_availability(self.availability_pct) - fmt.shown_availability(self.prev_availability_pct), 2)

    @property
    def active_institutions_change(self) -> Optional[int]:
        if self.active_institutions is None or self.prev_active_institutions is None:
            return None
        return self.active_institutions - self.prev_active_institutions

    @property
    def inactive_models(self) -> Optional[int]:
        if self.total_models is None or self.active_models is None:
            return None
        return max(0, self.total_models - self.active_models)

    @property
    def avg_daily_requests(self) -> Optional[float]:
        if self.total_requests is None or self.days is None:
            return None
        return self.total_requests / self.days


def _range(period: UsagePeriod) -> AbsoluteRange:
    return AbsoluteRange(start=period.start, end=period.end)


def _trailing_day(period: UsagePeriod) -> UsagePeriod:
    """The BURN_RATE_WINDOW before the period's end. A whole-day report ends
    at IST midnight, so the window is its last IST day, read from daily_usage
    (usage_events keeps only its last few days, so a re-run of an older
    period would find nothing there). A sub-day report's window rarely starts
    at an IST midnight, so it reads usage_events (the "today" source)."""
    if period.uses_daily_usage:
        return UsagePeriod("custom", period.to_date, period.to_date, ist_midnight(period.to_date), period.end)
    start = period.end - BURN_RATE_WINDOW
    last = period.end - timedelta(microseconds=1)
    return UsagePeriod("today", start.astimezone(IST).date(), last.astimezone(IST).date(), start, period.end)


class UsageReportCollector:
    """Each auth/core session is a single AsyncSession, which is not safe for
    concurrent use, so every figure is fetched sequentially."""

    def __init__(self, metering: MeteringService, auth_db: AsyncSession, core_db: AsyncSession) -> None:
        self._metering = metering
        self._auth_db = auth_db
        self._core_db = core_db

    async def collect(self, report_period: ReportPeriod, now: Optional[datetime] = None) -> ReportData:
        """Raises ValueError for a period that hasn't ended or that Prometheus no
        longer fully retains — either would report silently wrong numbers."""
        now = now or datetime.now(timezone.utc)
        period = report_period.usage_period(now)
        await self._metering.refresh_retention()
        edge = retention_edge(now)
        if period.start < edge:
            raise ValueError(
                f"{report_period.label} starts before the oldest retained metering data "
                f"({edge:%Y-%m-%d}); its request figures would be incomplete"
            )
        prev = report_period.previous().usage_period(now)
        prev_retained = prev.start >= edge
        data = ReportData(period=report_period, generated_at=now)
        rng = _range(period)

        data.platform_health = await self._try(data, "platform_health", self._platform_health(period))
        data.availability_pct = await self._try(data, "availability", self._availability(rng))
        if prev_retained and data.availability_pct is not None:
            # None here just means no comparison (e.g. not yet scraped then).
            data.prev_availability_pct = await self._try(
                data, "availability_vs_previous", self._availability(_range(prev), required=False)
            )
        data.total_requests = await self._try(data, "total_requests", self._metering.inference_request_total(rng))
        if prev_retained:
            data.prev_total_requests = await self._try(
                data, "requests_vs_previous", self._metering.inference_request_total(_range(prev))
            )

        await self._collect_models(data, rng)
        await self._collect_adoption(data, period, prev, prev_retained)
        data.budget = await self._try(data, "budget", self._budget_summary())
        data.period_spend = await self._try(data, "period_spend", self._period_spend(period))
        if data.period_spend is not None:
            data.top_by_spend = await self._try(data, "top_by_spend", self._top_by_spend(data.period_spend)) or []
        data.trailing_spend = await self._try(data, "burn_rate", self._period_spend(_trailing_day(period)))
        return data

    # ── sections ────────────────────────────────────────────────────────────

    async def _collect_models(self, data: ReportData, rng: AbsoluteRange) -> None:
        data.total_models = await self._try(data, "total_models", self._registry_count())
        by_task = await self._try(data, "models_by_task", self._metering.registry_model_counts_by_task())
        if by_task is not None:
            data.models_by_task = {task_display_name(task): n for task, n in by_task.items()}
        breakdown = await self._try(
            data, "model_usage", self._metering.model_breakdown(tenant=None, time_range=rng)
        )
        if breakdown is not None and not breakdown["model_totals"] and data.total_requests:
            # model_breakdown returns empty instead of raising when Prometheus
            # fails; requests with no model at all means that, not "0 models used".
            logger.warning("usage report: model_usage unavailable (no model rows for %s requests)",
                           data.total_requests)
            data.failed.append("model_usage")
            breakdown = None
        if breakdown is not None:
            # Active = at least one (rounded) request, as total_requests rounds:
            # an extrapolated fraction of a request is not a model in use.
            used = [m for m in breakdown["model_totals"] if round(m["requests"]) >= 1]
            kpis = MeteringService.model_consumption_kpis(breakdown["services"], used)
            data.active_models = kpis["active_models"]
            _, ranked, _ = MeteringService.model_consumption_ranking(used, TOP_N)
            data.top_models = [
                RankedModel(m["model_name"], task_display_name(m.get("task_type")), m["consumption_pct"])
                for m in ranked
            ]

    async def _collect_adoption(
        self, data: ReportData, period: UsagePeriod, prev: UsagePeriod, prev_retained: bool
    ) -> None:
        data.total_institutions = await self._try(
            data, "total_institutions",
            self._scalar("SELECT COUNT(*) FROM tenants WHERE created_at < :end", end=period.end),
        )
        data.new_institutions = await self._try(
            data, "new_institutions",
            self._scalar(
                "SELECT COUNT(*) FROM tenants WHERE created_at >= :start AND created_at < :end",
                start=period.start, end=period.end,
            ),
        )
        data.total_applications = await self._try(
            data, "total_applications",
            self._scalar("SELECT COUNT(*) FROM applications WHERE created_at < :end", end=period.end),
        )

        active_ids = await self._try(data, "active_institutions", self._metering.active_tenant_ids(_range(period)))
        prev_ids = None
        if prev_retained:
            prev_ids = await self._try(
                data, "active_institutions_previous", self._metering.active_tenant_ids(_range(prev))
            )
        if active_ids is not None:
            data.active_institutions = len(active_ids)
        if prev_ids is not None:
            data.prev_active_institutions = len(prev_ids)
        if active_ids is not None and prev_ids is not None:
            data.dormant_institutions = await self._try(
                data, "dormant_institutions", self._dormant_count(active_ids | prev_ids, prev.start)
            )

        data.active_applications = await self._try(
            data, "active_applications", self._metering.active_application_count(_range(period))
        )

        usage = await self._try(data, "institution_usage", self._metering.tenant_task_usage(_range(period)))
        if usage is not None:
            data.requests_by_task = sorted(
                ((task_display_name(t), n) for t, n in usage["task_totals"].items()),
                key=lambda x: x[1], reverse=True,
            )
            grand = usage["grand_total"]
            data.top_institutions = [
                RankedInstitution(
                    name=t["tenant"],
                    share_pct=t["total"] / grand * 100 if grand else 0.0,
                    main_tasks=[
                        task_display_name(task)
                        for task, _ in sorted(t["tasks"].items(), key=lambda x: x[1], reverse=True)[:2]
                    ],
                )
                for t in usage["tenants"][:TOP_N]
            ]

    # ── queries ─────────────────────────────────────────────────────────────

    async def _registry_count(self) -> int:
        """registry_model_count() returns None instead of raising when the DB
        query fails; raise here so the figure is recorded as failed, not shown
        as "Not available" in a report sent without --allow-partial."""
        count = await self._metering.registry_model_count()
        if count is None:
            raise RuntimeError("model registry unavailable")
        return count

    async def _scalar(self, sql: str, **params) -> int:
        return int((await self._auth_db.execute(text(sql), params)).scalar() or 0)

    async def _dormant_count(self, recently_active: set[str], onboarded_before: datetime) -> int:
        """ACTIVE institutions onboarded before the previous period that had no
        requests in either this period or the previous one."""
        rows = await self._auth_db.execute(
            text("SELECT id FROM tenants WHERE status = 'ACTIVE' AND created_at < :before"),
            {"before": onboarded_before},
        )
        return sum(1 for (tid,) in rows.all() if str(tid) not in recently_active)

    async def _budget_summary(self) -> BudgetSummary:
        rows = (
            await self._auth_db.execute(
                text(
                    "SELECT id, organisation FROM tenants "
                    "WHERE allocated_budget IS NOT NULL AND status <> 'DEACTIVATED'"
                )
            )
        ).all()
        names = {str(r.id): r.organisation for r in rows}
        budgets = await UsageRepository(self._core_db).get_tenant_budgets(list(names), self._auth_db)
        nearing_pct = await get_nearing_exhaustion_pct(self._core_db)
        allocated = spent = remaining = Decimal("0")
        exhausted = nearing = 0
        for b in budgets.values():
            allocated += b.budget_limit
            spent += b.spent
            remaining += b.available_balance
            status = classify_budget(b.spent, b.budget_limit, nearing_pct)
            if status is BudgetStatus.EXHAUSTED:
                exhausted += 1
            elif status is BudgetStatus.NEARING_EXHAUSTION:
                nearing += 1
        return BudgetSummary(allocated, spent, remaining, exhausted, nearing, nearing_pct)

    async def _top_by_spend(self, spend: PeriodSpend) -> list[InstitutionSpend]:
        """The TOP_N institutions by spend in the period, with each one's
        share of all spend in the period."""
        ranked = sorted(
            ((tid, amount) for tid, amount in spend.by_tenant.items() if amount > 0),
            key=lambda x: x[1], reverse=True,
        )[:TOP_N]
        ids = [int(tid) for tid, _ in ranked if tid.isdigit()]
        names: dict[str, str] = {}
        if ids:
            rows = await self._auth_db.execute(
                text("SELECT id, organisation FROM tenants WHERE id = ANY(:ids)"), {"ids": ids}
            )
            names = {str(r.id): r.organisation for r in rows.all()}
        return [
            InstitutionSpend(names.get(tid) or tid, amount, float(amount / spend.amount * 100))
            for tid, amount in ranked
        ]

    async def _platform_health(self, period: UsagePeriod) -> Optional[PlatformHealth]:
        """None when request rows had not started by the end of the period."""
        usage = MeteringUsageRepository(self._core_db)
        if await usage.request_rows_from(period.start, period.end) is None:
            return None
        requests, server_errors = await usage.server_errors(period.start, period.end)
        health = PlatformHealth(requests=requests, server_errors=server_errors)
        since = await usage.response_times_from(period.end)
        if since is None:
            return health
        health.tracked_from = max(period.start, since)
        tracked = (await usage.aggregate(health.tracked_from, period.end)).get((), UsageAgg())
        health.tracked_requests, health.fallbacks = tracked.requests, tracked.fallback
        # Average, not P95: a percentile can't be built from daily_usage, so
        # once usage_events keeps only its last few days (pyjob's
        # USAGE_EVENTS_RETENTION) a weekly or monthly P95 would cover
        # just those days. Failed requests are included, as in the rollup.
        health.avg_latency_ms = tracked.avg_response_time_ms
        return health

    async def _availability(self, rng: AbsoluteRange, required: bool = True) -> Optional[float]:
        """Raises without a namespace configured, or when Prometheus has no
        readiness sample for the deployments in the period and ``required``:
        a wrong name or namespace must fail the figure, not mail
        "Not available" unflagged."""
        namespace = (settings.usage_report_availability_namespace or "").strip()
        if not namespace:
            raise RuntimeError("USAGE_REPORT_AVAILABILITY_NAMESPACE is not set")
        pct = await self._metering.availability_pct(rng, availability_deployments(), namespace)
        if pct is None and required:
            raise RuntimeError(
                f"no kube_pod_status_ready samples for {settings.usage_report_availability_deployments!r} "
                f"in namespace {namespace!r} in the period"
            )
        return pct

    async def _period_spend(self, period: UsagePeriod) -> Optional[PeriodSpend]:
        """None when usage recording had not started by the end of the period."""
        repo = UsageRepository(self._core_db)
        data_from = await repo.get_usage_data_from(period)
        if data_from is None:
            return None
        by_tenant: dict[str, Decimal] = {}
        for r in await repo.get_period_usage(period):
            tid = str(r.tenant_id)
            by_tenant[tid] = by_tenant.get(tid, Decimal("0")) + _decimal(r.cost)
        amount = sum(by_tenant.values(), Decimal("0"))
        return PeriodSpend(amount, data_from if data_from > period.start else None, by_tenant)

    # ── helpers ─────────────────────────────────────────────────────────────

    async def _try(self, data: ReportData, name: str, coro: Awaitable[T]) -> Optional[T]:
        """One figure failing (Prometheus down, a DB error) leaves it unavailable
        instead of aborting the report. A failed query aborts its session's
        transaction, so roll back before the next query reuses it."""
        try:
            return await coro
        except Exception:
            logger.warning("usage report: %s unavailable", name, exc_info=True)
            data.failed.append(name)
            for session in (self._auth_db, self._core_db):
                try:
                    await session.rollback()
                except Exception:
                    logger.warning("usage report: rollback after %s failed", name, exc_info=True)
            return None
