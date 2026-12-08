"""Application-level usage repository.

All-time spend comes from budget_usage, keyed by api_key_id only (no
application_id, no billing_month — see BudgetUsage model). Spend in a Usage
Dashboard period comes from usage_events / daily_usage (see period_usage).
Rolling either up to application/tenant level is done by the service layer,
which resolves api_key -> application -> tenant via auth_db.
"""
from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional

from sqlalchemy import Date, Integer, cast, distinct, func, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pay_per_use.budget_usage import BudgetUsage
from app.models.pay_per_use.daily_usage import DailyUsage
from app.models.pay_per_use.usage_event import UsageEvent
from app.repositories.pay_per_use.period_usage import (
    period_sources,
    usage_data_from,
    usage_events_source,
)
from app.utils.usage_period import UsagePeriod

Granularity = Literal["hour", "day", "week"]


class ApplicationUsageRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get_usage_data_from(self, period: UsagePeriod) -> Optional[datetime]:
        """When the usage data begins inside ``period`` (see period_usage.usage_data_from)."""
        return await usage_data_from(self._db, period)

    async def get_spend_by_api_key_ids(self, api_key_ids: list[int]) -> dict[int, Decimal]:
        """{api_key_id: api_key_budget_used} for the given keys.

        A key with no budget_usage row yet (spend hasn't accrued, or the
        write path hasn't caught up) is simply absent — callers treat that
        as spend=0.
        """
        if not api_key_ids:
            return {}
        stmt = select(BudgetUsage.api_key_id, BudgetUsage.api_key_budget_used).where(
            BudgetUsage.api_key_id.in_(api_key_ids)
        )
        result = await self._db.execute(stmt)
        return {row.api_key_id: row.api_key_budget_used or Decimal("0") for row in result.all()}

    async def get_period_spend_by_api_key_ids(
        self, period: UsagePeriod, api_key_ids: list[int],
    ) -> dict[int, Decimal]:
        """{api_key_id: spend in ``period``} for the given keys, from
        usage_events and / or daily_usage (see period_sources), added up. A
        key with no usage in the period is absent (spend 0)."""
        if not api_key_ids:
            return {}
        spend: dict[int, Decimal] = {}
        for source in period_sources(period):
            m = source.model
            stmt = (
                select(m.api_key_id, func.sum(source.total_cost).label("spend"))
                .where(source.in_period, m.api_key_id.in_(api_key_ids))
                .group_by(m.api_key_id)
            )
            for row in (await self._db.execute(stmt)).all():
                spend[row.api_key_id] = spend.get(row.api_key_id, Decimal("0")) + (row.spend or Decimal("0"))
        return spend

    async def get_spend_by_bucket(
        self, period: UsagePeriod, api_key_ids: list[int], granularity: Granularity,
    ) -> tuple[dict[int, tuple[Decimal, int]], dict[int, Decimal]]:
        """({bucket index: (spend, API keys with spend)}, {day index: spend})
        in ``period`` for the given keys, both counted from 0 at the period's
        start. Buckets are hours, IST days or 7-day blocks; the day sums are
        only read for weeks (for hours and days the buckets already give them).
        Hours read usage_events for the whole period, since daily_usage has
        nothing finer than a day."""
        if not api_key_ids:
            return {}, {}
        if granularity == "hour":
            hour = func.floor(func.extract("epoch", UsageEvent.occurred_at - period.start) / 3600)
            sources = [(usage_events_source(period.start, period.end), hour)]
        else:
            ist_day = cast(func.timezone("Asia/Kolkata", UsageEvent.occurred_at), Date)
            sources = [
                (s, (DailyUsage.usage_date if s.model is DailyUsage else ist_day) - period.from_date)
                for s in period_sources(period)
            ]
        spend = union_all(*(
            select(
                cast(slot, Integer).label("slot"),
                source.model.api_key_id.label("api_key_id"),
                source.total_cost.label("cost"),
            ).where(source.in_period, source.model.api_key_id.in_(api_key_ids))
            for source, slot in sources
        )).subquery()

        bucket = spend.c.slot.op("/")(7) if granularity == "week" else spend.c.slot
        rows = (await self._db.execute(
            select(
                bucket.label("bucket"),
                func.sum(spend.c.cost).label("spend"),
                func.count(distinct(spend.c.api_key_id)).filter(spend.c.cost > 0).label("keys"),
            ).group_by(bucket)
        )).all()
        buckets = {r.bucket: (r.spend or Decimal("0"), r.keys) for r in rows}

        days: dict[int, Decimal] = {}
        if granularity == "week":
            day_rows = (await self._db.execute(
                select(spend.c.slot, func.sum(spend.c.cost).label("spend")).group_by(spend.c.slot)
            )).all()
            days = {r.slot: r.spend or Decimal("0") for r in day_rows}
        return buckets, days
