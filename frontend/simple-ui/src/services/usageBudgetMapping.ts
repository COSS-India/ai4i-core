/**
 * Usage Dashboard — Budget tab: maps the pay-per-use usage responses to
 * the tab's data model (types/usageBudget.ts). Pure; no I/O.
 */
import { INSTITUTIONS } from "../config/constants";
import type { MeteringPeriodEcho } from "../types/metering";
import type {
  ApiKeyBudgetLine,
  ApplicationBudgetLine,
  BudgetLines,
  BudgetStatusCounts,
  BudgetSummary,
  InstitutionBudgetLine,
  LinePeriodSpend,
  SpendActivity,
  SpendBucket,
} from "../types/usageBudget";
import type {
  ApplicationUsageDetailDto,
  ApplicationUsagePageItem,
  ApplicationUsageSummaryDto,
  SpendActivityDto,
  TenantBudgetResponse,
  TenantUsagePageItem,
  UsageSummaryBudgetResponse,
} from "./dto/schemas/usageBudget";

/** usage-tenants' tierId for an institution with no tier. */
const UNASSIGNED_TIER_ID = "unassigned";

const sum = (values: readonly number[]): number => values.reduce((total, v) => total + v, 0);

// ---------------------------------------------------------------- spend activity

function spendBucket(dto: SpendActivityDto["buckets"][number]): SpendBucket {
  return { start: dto.start, end: dto.end, spend: dto.spend, linesSpending: dto.entitiesSpending };
}

/** The API's spend-over-time block; null when the response has none. */
export function spendActivity(dto: SpendActivityDto | null | undefined): SpendActivity | null {
  if (!dto) return null;
  return {
    granularity: dto.granularity,
    total: dto.total,
    previousTotal: dto.previousTotal,
    averagePerBucket: dto.averagePerBucket,
    highestBucket: dto.highestBucket ? spendBucket(dto.highestBucket) : null,
    linesTotal: dto.entitiesTotal,
    buckets: dto.buckets.map(spendBucket),
  };
}

// ---------------------------------------------------------------- platform

/**
 * All Institutions overview. With noBudgetInstitutions the API covers every
 * institution: the total is those with a budget plus those without, and
 * Exhausted and No Budget are its counts. Without it, all are null and the
 * counts come from the lines.
 */
export function platformSummary(response: UsageSummaryBudgetResponse): BudgetSummary {
  const { budget } = response;
  const noBudget = budget.noBudgetInstitutions ?? null;
  return {
    level: "platform",
    subject: {
      id: null,
      name: `All ${INSTITUTIONS}`,
      budget: { allocated: budget.institutions > 0 ? budget.allocated : null, spent: budget.spent },
    },
    lineTotal: noBudget == null ? null : budget.institutions + noBudget,
    apiStatusCounts: noBudget == null ? null : { exhausted: budget.exceededTenants, none: noBudget },
  };
}

function institutionPeriodSpend(item: TenantUsagePageItem): LinePeriodSpend {
  return {
    spend: item.periodSpend,
    tiers: item.tierBreakdown.map((tier) => ({
      tierId: tier.tierId,
      tierName: tier.tierName,
      spend: sum(tier.taskTypes.map((t) => t.periodUsage.cost)),
    })),
  };
}

export function institutionLines(
  items: readonly TenantUsagePageItem[],
  period: MeteringPeriodEcho,
  activity: SpendActivityDto | null | undefined = null,
): BudgetLines<InstitutionBudgetLine> {
  const byLine: Record<string, LinePeriodSpend> = {};
  const lines = items.map<InstitutionBudgetLine>((item) => {
    byLine[item.tenantId] = institutionPeriodSpend(item);
    return {
      kind: "institution",
      id: item.tenantId,
      name: item.tenantName || item.tenantId,
      budget: { allocated: item.budget.limit, spent: item.budget.spent },
      tier: item.tierId && item.tierId !== UNASSIGNED_TIER_ID ? { id: item.tierId, name: item.tier } : null,
    };
  });
  return {
    level: "platform",
    period,
    lines,
    byLine,
    periodTotal: sum(items.map((i) => i.periodSpend)),
    activity: spendActivity(activity),
  };
}

// ---------------------------------------------------------------- institution

/**
 * The institution's overview. The budget is the institution's own, from its
 * tenant record (the same figures as its All Institutions row): the
 * applications summary's allocatedBudget is the sum of the applications'
 * budgets, which is not the institution's budget. The summary gives only the
 * application count.
 */
export function institutionSummary(
  tenantId: string,
  name: string,
  tenant: TenantBudgetResponse,
  applications: ApplicationUsageSummaryDto,
): BudgetSummary {
  return {
    level: "institution",
    subject: {
      id: tenantId,
      name,
      budget: { allocated: tenant.budget.limit, spent: tenant.budget.spent },
    },
    lineTotal: applications.totalApplications,
    apiStatusCounts: null,
  };
}

export function applicationLines(
  items: readonly ApplicationUsagePageItem[],
  period: MeteringPeriodEcho,
  activity: SpendActivityDto | null | undefined = null,
): BudgetLines<ApplicationBudgetLine> {
  const byLine: Record<string, LinePeriodSpend> = {};
  const lines = items.map<ApplicationBudgetLine>((item) => {
    const id = String(item.applicationId);
    byLine[id] = { spend: item.periodSpend.amount };
    return {
      kind: "application",
      id,
      name: item.name,
      budget: { allocated: item.allocatedBudget.amount, spent: item.spendBudget.amount },
    };
  });
  return {
    level: "institution",
    period,
    lines,
    byLine,
    periodTotal: sum(items.map((i) => i.periodSpend.amount)),
    activity: spendActivity(activity),
  };
}

// ---------------------------------------------------------------- application

export function applicationSummary(response: ApplicationUsageDetailDto): BudgetSummary {
  return {
    level: "application",
    subject: {
      id: String(response.applicationId),
      name: response.applicationName,
      budget: { allocated: response.allocatedBudget.amount, spent: response.spendBudget.amount },
    },
    lineTotal: response.apiKeys.length,
    apiStatusCounts: null,
  };
}

export function apiKeyLines(response: ApplicationUsageDetailDto): BudgetLines<ApiKeyBudgetLine> {
  const byLine: Record<string, LinePeriodSpend> = {};
  const lines = response.apiKeys.map<ApiKeyBudgetLine>((key) => {
    const id = String(key.keyId);
    byLine[id] = { spend: key.periodSpend.amount };
    return {
      kind: "apiKey",
      id,
      name: key.keyName,
      maskedKey: key.maskedKey,
      isActive: key.isActive,
      budget: { allocated: key.allocatedBudget.amount, spent: key.spendBudget.amount },
    };
  });
  return {
    level: "application",
    period: response.period,
    lines,
    byLine,
    periodTotal: sum(response.apiKeys.map((k) => k.periodSpend.amount)),
    activity: spendActivity(response.spendActivity),
  };
}
