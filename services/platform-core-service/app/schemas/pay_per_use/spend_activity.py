"""Spend Activity — the Usage Dashboard's spend-over-time chart, shared by
/usage-tenants (scope: every institution), /usage-applications (scope: one
institution's applications) and /usage-application (scope: one application's
API keys)."""
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel


class SpendBucket(BaseModel):
    start: datetime
    end: datetime
    spend: float
    # Distinct institutions/applications/API keys (matching the endpoint's
    # scope) that spent in this bucket — the hover tooltip's second line.
    entitiesSpending: int


class SpendActivity(BaseModel):
    granularity: Literal["hour", "day", "week"]
    total: float
    previousTotal: float
    averagePerBucket: float
    # None only when the period has no buckets at all (period.days == 0,
    # which resolve_period never produces — effectively always set).
    highestBucket: Optional[SpendBucket] = None
    # Institutions/applications/API keys in scope for the whole period (not
    # just the ones with spend) — the hover tooltip's "N of <entitiesTotal>"
    # denominator. For applications/API keys this is reused from the count
    # the endpoint already computes for its list (totalApplications,
    # totalApiKeys — their whole roster, not a separate query); institutions
    # has no such period-independent roster already in hand
    # (TenantHierarchicalListResponse.total is institutions WITH usage, the
    # list's own pagination count), so get_tenant_list queries every active
    # institution separately for this field.
    entitiesTotal: int
    buckets: list[SpendBucket]
