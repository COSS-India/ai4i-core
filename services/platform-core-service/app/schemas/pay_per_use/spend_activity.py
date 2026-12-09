"""Spend Activity — the Usage Dashboard's spend-over-time chart. The math is
shared by /usage-tenants (scope: every institution), /usage-applications
(scope: one institution's applications) and /usage-application (scope: one
application's API keys), but each scope gets its own schema so the entity
count/bucket fields read as institutionTotal/applicationTotal/apiKeyTotal
rather than a generic, scope-ambiguous "entitiesTotal"."""
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel


class _SpendBucketBase(BaseModel):
    start: datetime
    end: datetime
    spend: float


class _SpendActivityBase(BaseModel):
    granularity: Literal["hour", "day", "week"]
    total: float
    previousTotal: float
    averagePerDay: float


class InstitutionSpendBucket(_SpendBucketBase):
    # Distinct institutions that spent in this bucket — the hover tooltip's
    # second line.
    institutionSpending: int


class InstitutionSpendActivity(_SpendActivityBase):
    # None only when the period has no buckets at all (period.days == 0,
    # which resolve_period never produces — effectively always set).
    highestDay: Optional[InstitutionSpendBucket] = None
    # Institutions in scope for the whole period (not just the ones with
    # spend) — the hover tooltip's "N of <institutionTotal>" denominator.
    # get_tenant_list queries every active institution for this field.
    institutionTotal: int
    buckets: list[InstitutionSpendBucket]


class ApplicationSpendBucket(_SpendBucketBase):
    # Distinct applications that spent in this bucket — the hover tooltip's
    # second line.
    applicationSpending: int


class ApplicationSpendActivity(_SpendActivityBase):
    highestDay: Optional[ApplicationSpendBucket] = None
    # Applications in scope for the whole period (not just the ones with
    # spend) — the hover tooltip's "N of <applicationTotal>" denominator.
    # Reused from the institution's whole application roster
    # (len(applications), unfiltered), not a separate query.
    applicationTotal: int
    buckets: list[ApplicationSpendBucket]


class ApiKeySpendBucket(_SpendBucketBase):
    # Distinct API keys that spent in this bucket — the hover tooltip's
    # second line.
    apiKeySpending: int


class ApiKeySpendActivity(_SpendActivityBase):
    highestDay: Optional[ApiKeySpendBucket] = None
    # API keys in scope for the whole period (not just the ones with spend)
    # — the hover tooltip's "N of <apiKeyTotal>" denominator. Reused from the
    # endpoint's own roster count (totalApiKeys), not a separate query.
    apiKeyTotal: int
    buckets: list[ApiKeySpendBucket]
