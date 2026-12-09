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


def build_spend_activity(buckets, previous_buckets, granularity: str, entities_total: int) -> SpendActivity:
    """``buckets``/``previous_buckets`` are spend_buckets' rows for the
    period and its previous_period() respectively, both already fetched at
    the same granularity. total is buckets' own sum (not a separate query),
    so the chart and the KPI can never disagree; averagePerBucket and
    highestBucket follow whatever granularity buckets were built at, per the
    Spend Activity KPIs' "Average per hour/day/week" / "Highest hour/day/week"
    labels."""
    total = sum((b.spend for b in buckets), Decimal("0"))
    previous_total = sum((b.spend for b in previous_buckets), Decimal("0"))
    highest = max(buckets, key=lambda b: b.spend, default=None)
    return SpendActivity(
        granularity=granularity,
        total=float(total),
        previousTotal=float(previous_total),
        averagePerBucket=float(total / len(buckets)) if buckets else 0.0,
        highestBucket=_to_bucket(highest) if highest is not None else None,
        entitiesTotal=entities_total,
        buckets=[_to_bucket(b) for b in buckets],
    )
