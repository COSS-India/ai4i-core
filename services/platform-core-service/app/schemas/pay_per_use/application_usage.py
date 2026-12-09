"""Response schemas for the Usage Dashboard's Applications tab: budget and
spend, next to requests, active applications and API keys.

Request figures count API-key requests as the Overview tab does (request rows
in usage_events, daily_usage for whole past days). Applications and API keys
are current figures from auth-service, whatever the period: an application
counts while its row exists, an API key while it is neither revoked nor
expired."""
from typing import Optional

from pydantic import BaseModel

from app.schemas.period import Period
from app.services.pay_per_use.budget_status import BudgetStatus


class MoneyPercent(BaseModel):
    amount: float
    percentage: float


class CountPercent(BaseModel):
    count: int
    percentage: float


class ActiveCount(BaseModel):
    """How many had at least one request in the period, as a % of outOf:
    every current API key, or every current application created before the
    period's end."""
    count: int
    outOf: int
    percentage: float


class FallbackCount(BaseModel):
    """Requests sent to a fallback service, each counted once, and their
    rate: % of the requests."""
    count: int
    rate: float


class InstitutionApplications(BaseModel):
    """An institution's applications and requests in the period, for
    /usage-tenants (the Applications tab's All Institutions view).
    totalApplications: current applications, whatever the period.
    activeApplications: those with requests in the period, out of those
    created before its end. requests.percentage: % of every institution's
    requests; successful/failed/fallback: % of this institution's own."""
    totalApplications: int = 0
    activeApplications: ActiveCount = ActiveCount(count=0, outOf=0, percentage=0.0)
    requests: CountPercent = CountPercent(count=0, percentage=0.0)
    successful: CountPercent = CountPercent(count=0, percentage=0.0)
    failed: CountPercent = CountPercent(count=0, percentage=0.0)
    fallback: FallbackCount = FallbackCount(count=0, rate=0.0)


class AllInstitutionsApplications(InstitutionApplications):
    """InstitutionApplications summed over every institution, listed or
    not, for the All Institutions KPI cards. institutionCount: every
    institution, with or without applications; institutionsWithApplications:
    those with at least one."""
    institutionCount: int = 0
    institutionsWithApplications: int = 0


class TopApplication(BaseModel):
    """One of the applications with the most requests across every
    institution (the All Institutions Top Applications panel).
    requests.percentage: % of every institution's requests."""
    applicationId: int
    name: str
    tenantId: str
    tenantName: str
    requests: CountPercent


class ApplicationUsageSummaryResponse(BaseModel):
    """One institution. activeApplications: its applications with requests
    in the period."""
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
    activeApplications: ActiveCount = ActiveCount(count=0, outOf=0, percentage=0.0)


class ApplicationRequests(BaseModel):
    """An application's requests in the period. requests.percentage is % of the
    institution's requests, deleted applications' included, as the drill-down's totalRequests;
    successful/failed/fallback are % of the application's own requests.
    createdAfterPeriod marks an application created after the period, so it
    couldn't have had requests in it."""
    requests: CountPercent = CountPercent(count=0, percentage=0.0)
    successful: CountPercent = CountPercent(count=0, percentage=0.0)
    failed: CountPercent = CountPercent(count=0, percentage=0.0)
    fallback: FallbackCount = FallbackCount(count=0, rate=0.0)
    createdAfterPeriod: bool = False


class AllInstitutionsApplicationRow(ApplicationRequests):
    """One application in the All Institutions applications table
    (/usage-tenants' applicationList), with its institution.
    requests.percentage: % of every institution's requests."""
    applicationId: int
    name: str
    tenantId: str
    tenantName: str


class AllInstitutionsApplicationList(BaseModel):
    """A page of every application across all institutions. total counts
    the rows that match applicationSearch and applicationShow; totalRequests
    is every institution's requests."""
    data: list[AllInstitutionsApplicationRow] = []
    total: int = 0
    totalRequests: int = 0


class ApplicationUsageListItem(ApplicationRequests):
    applicationId: int
    name: str
    domain: str | None = None
    # allocatedBudget.percentage is % of the institution's total budget.
    # spendBudget/remainingBudget (all-time) and periodSpend (the selected
    # period) percentages are % of this application's OWN allocation.
    allocatedBudget: MoneyPercent
    spendBudget: MoneyPercent
    remainingBudget: MoneyPercent
    periodSpend: MoneyPercent


class ApplicationUsageListResponse(BaseModel):
    """A page of the Applications table. total counts the rows that match the
    search and filters; totalRequests is the institution's requests, deleted
    applications' included."""
    period: Period
    data: list[ApplicationUsageListItem]
    total: int
    totalRequests: int = 0


class ApiKeyUsageItem(BaseModel):
    """isCurrent: neither revoked (isActive) nor expired — API Key
    Performance lists current keys only. requests.percentage is % of the
    application's requests; successful/failed % of the key's own. budgetStatus
    classifies all-time spend against the key's allocation, with the
    configured Nearing Exhaustion threshold (budgetUsedPct is
    spendBudget.percentage)."""
    keyId: int
    keyName: str
    maskedKey: str
    isActive: bool
    isCurrent: bool = True
    requests: CountPercent = CountPercent(count=0, percentage=0.0)
    successful: CountPercent = CountPercent(count=0, percentage=0.0)
    failed: CountPercent = CountPercent(count=0, percentage=0.0)
    budgetStatus: BudgetStatus = BudgetStatus.NO_BUDGET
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


class ApplicationRequestPerformance(BaseModel):
    """The drill-down's Request Performance KPIs: totalRequests as % of the
    institution's requests (institutionRequests), successful as % of the
    application's, activeApiKeys out of its current keys, and fallback with
    its rate."""
    institutionRequests: int
    totalRequests: CountPercent
    successful: CountPercent
    failed: CountPercent
    activeApiKeys: ActiveCount
    fallback: FallbackCount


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
    requestPerformance: Optional[ApplicationRequestPerformance] = None
