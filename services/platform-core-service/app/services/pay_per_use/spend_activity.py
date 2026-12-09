"""Spend Activity assembly — shared by UsageService and
ApplicationUsageService: each fetches its own scope's buckets (see
period_usage.spend_buckets and its three repository call sites) and hands
them here to build the response block. The calculation is identical for
every scope; only the output schema's field names differ (institutionTotal/
applicationTotal/apikeyTotal), so callers pass which scope they're building
for and get back the matching schema."""
from decimal import Decimal
from typing import Literal

from app.schemas.pay_per_use.spend_activity import (
    ApiKeySpendActivity,
    ApiKeySpendBucket,
    ApplicationSpendActivity,
    ApplicationSpendBucket,
    InstitutionSpendActivity,
    InstitutionSpendBucket,
)

Scope = Literal["institution", "application", "api_key"]

# (activity schema, bucket schema, entity-total field name, entity-spending field name)
_SCHEMAS_BY_SCOPE = {
    "institution": (InstitutionSpendActivity, InstitutionSpendBucket, "institutionTotal", "institutionSpending"),
    "application": (ApplicationSpendActivity, ApplicationSpendBucket, "applicationTotal", "applicationSpending"),
    "api_key": (ApiKeySpendActivity, ApiKeySpendBucket, "apikeyTotal", "apikeySpending"),
}


def build_spend_activity(
    buckets, previous_buckets, day_buckets, granularity: str, entities_total: int, period_days: int,
    scope: Scope,
):
    """``buckets``/``previous_buckets`` are spend_buckets' rows for the
    period and its previous_period() respectively, both already fetched at
    ``granularity``. total is buckets' own sum (not a separate query), so the
    chart and the KPI can never disagree.

    ``day_buckets`` is always day-grain: ``buckets`` itself when granularity
    is already "day" (no extra query), otherwise a separate spend_buckets
    call at "day". The "Average per day" / "Highest day" KPIs are defined in
    calendar days regardless of the chart's granularity, so Today (hour
    buckets) and a >31-day range (week buckets) would otherwise report a
    per-hour or per-week figure under those labels.

    ``scope`` picks the response schema — "institution"/"application"/
    "api_key" — so the entity-count fields come back named institutionTotal/
    applicationTotal/apikeyTotal (and the per-bucket institutionSpending/
    applicationSpending/apikeySpending) instead of a scope-ambiguous generic
    name."""
    activity_cls, bucket_cls, total_field, spending_field = _SCHEMAS_BY_SCOPE[scope]

    def to_bucket(row):
        return bucket_cls(
            start=row.start, end=row.end, spend=float(row.spend), **{spending_field: row.entities_spending},
        )

    total = sum((b.spend for b in buckets), Decimal("0"))
    previous_total = sum((b.spend for b in previous_buckets), Decimal("0"))
    highest_day = max(day_buckets, key=lambda b: b.spend, default=None)
    return activity_cls(
        granularity=granularity,
        total=float(total),
        previousTotal=float(previous_total),
        averagePerDay=float(total / period_days) if period_days else 0.0,
        highestDay=to_bucket(highest_day) if highest_day is not None else None,
        buckets=[to_bucket(b) for b in buckets],
        **{total_field: entities_total},
    )
