"""Spend Activity assembly — shared by UsageService and
ApplicationUsageService: each fetches its own scope's buckets (see
period_usage.spend_buckets and its three repository call sites) and hands
them here to build the response block."""
from decimal import Decimal

from app.schemas.pay_per_use.spend_activity import SpendActivity, SpendBucket


def _to_bucket(row) -> SpendBucket:
    return SpendBucket(
        start=row.start, end=row.end, spend=float(row.spend), entitiesSpending=row.entities_spending,
    )


def build_spend_activity(
    buckets, previous_buckets, day_buckets, granularity: str, entities_total: int, period_days: int,
) -> SpendActivity:
    """``buckets``/``previous_buckets`` are spend_buckets' rows for the
    period and its previous_period() respectively, both already fetched at
    ``granularity``. total is buckets' own sum (not a separate query), so the
    chart and the KPI can never disagree.

    ``day_buckets`` is always day-grain: ``buckets`` itself when granularity
    is already "day" (no extra query), otherwise a separate spend_buckets
    call at "day". The "Average per day" / "Highest day" KPIs are defined in
    calendar days regardless of the chart's granularity, so Today (hour
    buckets) and a >31-day range (week buckets) would otherwise report a
    per-hour or per-week figure under those labels."""
    total = sum((b.spend for b in buckets), Decimal("0"))
    previous_total = sum((b.spend for b in previous_buckets), Decimal("0"))
    highest_day = max(day_buckets, key=lambda b: b.spend, default=None)
    return SpendActivity(
        granularity=granularity,
        total=float(total),
        previousTotal=float(previous_total),
        averagePerBucket=float(total / period_days) if period_days else 0.0,
        highestBucket=_to_bucket(highest_day) if highest_day is not None else None,
        entitiesTotal=entities_total,
        buckets=[_to_bucket(b) for b in buckets],
    )
