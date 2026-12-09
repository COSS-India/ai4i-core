"""Where a Usage Dashboard period's Postgres figures come from.

A period's whole past days read the daily_usage rollup (usage_date, the IST
day): pyjob's daily_usage_consolidation drops usage_events days once they
are past its retention, so daily_usage is the only table that keeps them.
usage_events (occurred_at in [start, end)) serves ``today``, and today's
part of a period that runs up to now (last 7 days, a custom range ending
today): the rollup only has a day once it has ended. Callers query
each of period_sources(period) and add the results up; nothing read here is
written back. Both tables carry the same unit and cost columns; only the
time column, the total-cost column and the unit-label column are named
differently.

Usage rows only: the Budget and Applications tabs show billed usage, so
request rows (one per request: a status, no units or cost — see UsageEvent)
are left out, and so are daily_usage groups made only of them (requests that
failed before anything was billed).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time as day_start, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Literal, Optional

from sqlalchemy import Boolean, DateTime, func, literal_column, not_, select
from sqlalchemy.ext.asyncio import AsyncSession

from sqlalchemy.sql.elements import ColumnElement

from app.models.pay_per_use.daily_usage import DailyUsage
from app.models.pay_per_use.usage_event import REQUEST_ROWS, UsageEvent
from app.utils.usage_period import IST, UsagePeriod, ist_midnight

_IST_NAME = "Asia/Kolkata"
_BUCKET_LENGTHS = {"hour": timedelta(hours=1), "day": timedelta(days=1), "week": timedelta(weeks=1)}


@dataclass(frozen=True)
class PeriodSource:
    model: Any                      # UsageEvent or DailyUsage
    time_column: ColumnElement      # occurred_at / usage_date
    in_period: ColumnElement        # WHERE clause selecting the period's usage rows
    total_cost: ColumnElement       # total_cost / cost (generated)
    unit: ColumnElement             # unit_of_measurement / unit


def _daily_usage_source(first_day: date, last_day: date) -> PeriodSource:
    return PeriodSource(
        model=DailyUsage,
        time_column=DailyUsage.usage_date,
        # daily_usage rows carry no status: a group made only of request
        # rows (REQUEST_ROWS) is one with no units and no cost.
        in_period=DailyUsage.usage_date.between(first_day, last_day)
        & ((DailyUsage.total_units > 0) | (DailyUsage.cost > 0)),
        total_cost=DailyUsage.cost,
        unit=DailyUsage.unit,
    )


def _usage_events_source(start: datetime, end: datetime) -> PeriodSource:
    return PeriodSource(
        model=UsageEvent,
        time_column=UsageEvent.occurred_at,
        in_period=(UsageEvent.occurred_at >= start) & (UsageEvent.occurred_at < end)
        & not_(literal_column(f"({REQUEST_ROWS})", Boolean)),
        total_cost=UsageEvent.total_cost,
        unit=UsageEvent.unit_of_measurement,
    )


def period_sources(period: UsagePeriod) -> list[PeriodSource]:
    """Where the period's usage is, earliest first. ``today`` (and a report's
    sub-day block): usage_events for the whole period. Otherwise daily_usage
    for the period's whole days, and usage_events for its last day when that
    is today, up to now (the period's end) — that day isn't rolled up yet."""
    if not period.uses_daily_usage:
        return [_usage_events_source(period.start, period.end)]
    last_day_whole = period.end >= ist_midnight(period.to_date + timedelta(days=1))
    last_rolled_day = period.to_date if last_day_whole else period.to_date - timedelta(days=1)
    sources = []
    if last_rolled_day >= period.from_date:
        sources.append(_daily_usage_source(period.from_date, last_rolled_day))
    if not last_day_whole:
        sources.append(_usage_events_source(max(period.start, ist_midnight(period.to_date)), period.end))
    return sources


def _bucket_expr(source: PeriodSource, granularity: str) -> ColumnElement:
    """The bucket's start as a timestamptz, in both sources' queries: IST
    wall-clock truncated to the bucket size, converted back to an instant.

    usage_events' occurred_at is a timestamptz; the double ``timezone()``
    round trip reads it as IST wall-clock, truncates there, then
    reinterprets the truncated wall-clock value as IST to get back an
    instant — the standard way to group a timestamptz by a local calendar
    boundary in Postgres.

    daily_usage's usage_date is a bare date, with no time or zone — it IS
    the IST day already, so it only needs that same final ``timezone()``
    step, no truncation ("day" buckets) or one truncation ("week"). The
    explicit cast to timestamp matters: Postgres resolves both
    ``timezone()`` and ``date_trunc()`` on a bare date by implicitly
    casting it to timestamptz first (as midnight in the session's
    timezone, UTC here) — the opposite overload from the one this needs,
    silently producing a naive, UTC-week-aligned result not keyed to IST.
    """
    if source.model is DailyUsage:
        naive = func.cast(source.time_column, DateTime())
        wall = naive if granularity == "day" else func.date_trunc(granularity, naive)
    else:
        wall = func.date_trunc(granularity, func.timezone(_IST_NAME, source.time_column))
    return func.timezone(_IST_NAME, wall)


def _floor_ist(dt: datetime, granularity: str) -> datetime:
    """The start of the hour/day/week (Postgres' Monday-start week) ``dt``
    (IST) falls in, back in UTC — the first bucket boundary spend_buckets
    enumerates from, matching what ``_bucket_expr`` groups rows into."""
    local = dt.astimezone(IST).replace(minute=0, second=0, microsecond=0)
    if granularity != "hour":
        local = local.replace(hour=0)
        if granularity == "week":
            local -= timedelta(days=local.weekday())
    return local.astimezone(timezone.utc)


async def spend_buckets(
    db: AsyncSession,
    period: UsagePeriod,
    granularity: Literal["hour", "day", "week"],
    entity_column: str,
    filters: Optional[dict[str, int]] = None,
) -> list[SimpleNamespace]:
    """Spend summed into granularity-sized buckets over ``period``, each with
    the number of distinct ``entity_column`` values (tenant_id/application_id/
    api_key_id) that spent in it — the Spend Activity chart's data, for any
    of its three scopes. Zero-filled: every hour/day/week in the period gets
    a bucket, spend 0 when nothing happened in it, so the chart has no gaps.

    hour granularity always reads usage_events directly — daily_usage has no
    finer-than-day grain, so unlike a scalar total (get_period_usage,
    get_period_spend_by_api_key_ids) a period_sources(period) split would be
    wrong for "yesterday" (whose scalar total correctly reads daily_usage,
    which can't give hour buckets). day/week reuse that split unchanged: a
    bucket straddling two sources (the week containing both rolled-up days
    and today) is merged below, spend summed and entities unioned — summing
    each source's own distinct count would double-count an entity active in
    both.
    """
    sources = (
        [_usage_events_source(period.start, period.end)]
        if granularity == "hour"
        else period_sources(period)
    )

    accum: dict[datetime, dict] = {}
    for source in sources:
        m = source.model
        entity_col = getattr(m, entity_column)
        bucket_expr = _bucket_expr(source, granularity)
        stmt = (
            select(
                bucket_expr.label("bucket"),
                func.sum(source.total_cost).label("spend"),
                func.array_agg(entity_col.distinct()).label("entities"),
            )
            .where(source.in_period, entity_col.is_not(None))
            .group_by(bucket_expr)
        )
        for col_name, value in (filters or {}).items():
            stmt = stmt.where(getattr(m, col_name) == value)

        for row in (await db.execute(stmt)).all():
            slot = accum.setdefault(row.bucket, {"spend": Decimal("0"), "entities": set()})
            slot["spend"] += row.spend or Decimal("0")
            slot["entities"].update(row.entities or [])

    length = _BUCKET_LENGTHS[granularity]
    starts = []
    t = _floor_ist(period.start, granularity)
    while t < period.end:
        starts.append(t)
        t += length

    return [
        SimpleNamespace(
            start=start.astimezone(IST),
            end=(start + length).astimezone(IST),
            spend=accum[start]["spend"] if start in accum else Decimal("0"),
            entities_spending=len(accum[start]["entities"]) if start in accum else 0,
        )
        for start in starts
    ]


def tenant_pks(tenant_ids: list[str]) -> list[int]:
    """usage_events/daily_usage.tenant_id is an integer; tenant ids arrive as
    strings (quota_usage, query params)."""
    return [int(t) for t in tenant_ids if t and t.isdigit()]


async def usage_data_from(db: AsyncSession, period: UsagePeriod) -> Optional[datetime]:
    """When the data period_sources(period) read begins inside ``period``:
    ``period.start`` when the table holds rows from before it (the period is
    fully covered), else the first row inside the period, else None (no data
    for the period at all). Platform-wide on purpose: it marks when recording
    began, so a period before it reads as "no data" rather than as "no usage"
    for any one institution.

    Bounded on purpose — never min() over the whole table, which no index on
    usage_events can answer (BRIN can't serve a min) and would scan every
    partition: the "anything earlier?" probe stops at the first row it finds
    (partitions older than the period hold rows whenever it's covered), and
    the in-period min() only runs when there's nothing earlier, reading no
    more than the period query itself does (via the occurred_at BRIN)."""
    sources = period_sources(period)
    earliest = sources[0]     # the probe for earlier rows asks the source the period starts in
    if earliest.model is DailyUsage:
        before = DailyUsage.usage_date < period.from_date
    else:
        before = UsageEvent.occurred_at < period.start
    if await db.scalar(select(earliest.time_column).where(before).limit(1)) is not None:
        return period.start
    for source in sources:
        first = await db.scalar(select(func.min(source.time_column)).where(source.in_period))
        if first is not None:
            if not isinstance(first, datetime):  # daily_usage.usage_date: an IST day
                first = datetime.combine(first, day_start(), tzinfo=IST).astimezone(timezone.utc)
            return first
    return None
