"""Response schemas for the Usage Dashboard's Applications tab: requests,
active applications and API keys (the budget figures stay in
application_usage.py)."""
from typing import Optional

from pydantic import BaseModel

from app.schemas.period import Period


class ActiveCount(BaseModel):
    """How many had at least one request in the period, as a % of all of
    them, next to the previous period. previousCount and vsPreviousPct are
    None when request rows don't cover the previous period."""
    count: int
    percentage: float
    previousCount: Optional[int] = None
    vsPreviousPct: Optional[float] = None


class ApplicationsWithoutApiKeys(BaseModel):
    count: int
    percentage: float
    institutionCount: int


class TotalApiKeys(BaseModel):
    count: int
    applicationsWithApiKeys: int


class ApplicationActivitySummaryResponse(BaseModel):
    """KPIs for one institution, or for all of them when no tenant_id is
    given. totalApplications, institutionCount, applicationsWithoutApiKeys
    and totalApiKeys are current figures, whatever the period."""
    period: Period
    totalApplications: int
    institutionCount: int
    activeApplications: ActiveCount
    applicationsWithoutApiKeys: ApplicationsWithoutApiKeys
    totalApiKeys: TotalApiKeys
    activeApiKeys: ActiveCount
