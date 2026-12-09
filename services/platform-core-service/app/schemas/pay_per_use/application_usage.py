"""Response schemas for the Usage Dashboard's Applications tab: budget and
spend, next to requests, active applications and API keys.

Request figures count API-key requests as the Overview tab does (request rows
in usage_events, daily_usage for whole past days). Applications and API keys
are current figures from auth-service, whatever the period: an application
counts while its row exists, an API key while it is neither revoked nor
expired."""
from pydantic import BaseModel

from app.schemas.period import Period


class MoneyPercent(BaseModel):
    amount: float
    percentage: float


class CountPercent(BaseModel):
    count: int
    percentage: float


class ActiveCount(BaseModel):
    """How many had at least one request in the period, as a % of outOf:
    every current application created before the period's end."""
    count: int
    outOf: int
    percentage: float


class FallbackCount(BaseModel):
    """Requests sent to a fallback service, each counted once, and their
    rate: % of the requests."""
    count: int
    rate: float


class ApplicationUsageSummaryResponse(BaseModel):
    """One institution, or all of them when no tenant_id is given. Requests
    KPIs: institutionCount (every institution in scope, with or without
    applications, whatever the period) and activeApplications (those with
    requests in it, counted as the Overview tab counts requests)."""
    period: Period
    totalApplications: int
    allocatedBudget: MoneyPercent
    spendBudget: MoneyPercent
    remainingBudget: MoneyPercent
    # Spend in the selected period (usage_events / daily_usage); percentage is
    # of the institution's budget.
    periodSpend: MoneyPercent
    # Describes spendBudget/remainingBudget only: always the constant
    # "lifetime", since they come from budget_usage, which has no time
    # dimension. periodSpend is the period-scoped figure.
    billingPeriod: str = "lifetime"
    institutionCount: int = 0
    activeApplications: ActiveCount = ActiveCount(count=0, outOf=0, percentage=0.0)


class ApplicationRequests(BaseModel):
    """An application's requests in the period. requests.percentage is % of every
    application's requests in scope (not just the filtered rows);
    successful/failed/fallback are % of the application's own requests.
    createdAfterPeriod marks an application created after the period, so it
    couldn't have had requests in it."""
    requests: CountPercent = CountPercent(count=0, percentage=0.0)
    successful: CountPercent = CountPercent(count=0, percentage=0.0)
    failed: CountPercent = CountPercent(count=0, percentage=0.0)
    fallback: FallbackCount = FallbackCount(count=0, rate=0.0)
    createdAfterPeriod: bool = False


class ApplicationUsageListItem(ApplicationRequests):
    applicationId: int
    name: str
    domain: str | None = None
    tenantId: int | None = None
    institutionName: str | None = None
    # allocatedBudget.percentage is % of the institution's total budget.
    # spendBudget/remainingBudget (all-time) and periodSpend (the selected
    # period) percentages are % of this application's OWN allocation.
    allocatedBudget: MoneyPercent
    spendBudget: MoneyPercent
    remainingBudget: MoneyPercent
    periodSpend: MoneyPercent


class ApplicationUsageListResponse(BaseModel):
    """A page of the Applications table. total counts the rows that match the
    search and filters; totalRequests is every application's requests in
    scope."""
    period: Period
    data: list[ApplicationUsageListItem]
    total: int
    totalRequests: int = 0


class ApiKeyUsageItem(BaseModel):
    keyId: int
    keyName: str
    maskedKey: str
    isActive: bool
    # allocatedBudget.percentage is % of the parent application's budget,
    # computed from the amount (see application_usage_service.py's
    # get_application_detail).
    # spendBudget/remainingBudget (all-time) and periodSpend (the selected
    # period) percentages are % of this key's OWN allocation.
    allocatedBudget: MoneyPercent
    spendBudget: MoneyPercent
    remainingBudget: MoneyPercent
    periodSpend: MoneyPercent


class ApplicationUsageTotals(BaseModel):
    allocatedBudget: float
    spendBudget: float
    remainingBudget: float
    periodSpend: float


class ApplicationUsageDetailResponse(BaseModel):
    period: Period
    applicationId: int
    applicationName: str
    domain: str | None = None
    allocatedBudget: MoneyPercent
    spendBudget: MoneyPercent
    remainingBudget: MoneyPercent
    periodSpend: MoneyPercent
    apiKeys: list[ApiKeyUsageItem]
    totals: ApplicationUsageTotals
