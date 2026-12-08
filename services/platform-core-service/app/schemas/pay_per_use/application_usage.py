"""Response schemas for the Usage Dashboard's Applications and Budget tabs."""
from typing import Literal, Optional

from pydantic import BaseModel

from app.schemas.period import Period
from app.services.pay_per_use.budget_status import BudgetStatus


class MoneyPercent(BaseModel):
    amount: float
    percentage: float


class ApplicationUsageSummaryResponse(BaseModel):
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


class ApplicationUsageListItem(BaseModel):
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
    period: Period
    data: list[ApplicationUsageListItem]
    total: int


class BudgetFigures(BaseModel):
    """Lifetime spend against a budget. allocated, remaining and the
    percentages are null when there is no budget (percentages also when it
    is 0); see budget_status.classify_budget for status."""

    allocated: Optional[float]
    spent: float
    remaining: Optional[float]
    usedPct: Optional[float]
    remainingPct: Optional[float]
    status: BudgetStatus


class KeyAllocation(BaseModel):
    """The application's budget assigned to its active API keys, and the rest."""

    assigned: float
    unassigned: float


class ApiKeyUsageItem(BaseModel):
    keyId: int
    keyName: str
    maskedKey: str
    isActive: bool
    budget: BudgetFigures
    periodSpend: float


class ApplicationUsageDetailResponse(BaseModel):
    period: Period
    applicationId: int
    applicationName: str
    domain: str | None = None
    budget: BudgetFigures
    keyAllocation: Optional[KeyAllocation]
    apiKeys: list[ApiKeyUsageItem]


class SpendBucket(BaseModel):
    start: str
    end: str
    spend: float
    apiKeysSpending: int


class HighestDay(BaseModel):
    date: str
    amount: float


class SpendActivityResponse(BaseModel):
    period: Period
    granularity: Literal["hour", "day", "week"]
    total: float
    previousTotal: float
    changePct: Optional[float]
    averagePerDay: float
    highestDay: Optional[HighestDay]
    apiKeysTotal: int
    buckets: list[SpendBucket]
