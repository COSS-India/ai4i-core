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
  BudgetSummary,
  InstitutionBudgetLine,
  LinePeriodSpend,
  SpendActivity,
  SpendBucket,
} from "../types/usageBudget";
import type {
  ApiKeySpendActivityDto,
  ApplicationSpendActivityDto,
  ApplicationUsageDetailDto,
  ApplicationUsagePageItem,
  ApplicationUsageSummaryDto,
  InstitutionSpendActivityDto,
  TenantBudgetResponse,
  TenantUsagePageItem,
  UsageSummaryBudgetResponse,
} from "./dto/schemas/usageBudget";

/** usage-tenants' tierId for an institution with no tier. */
const UNASSIGNED_TIER_ID = "unassigned";

const sum = (values: readonly number[]): number => values.reduce((total, v) => total + v, 0);

// ---------------------------------------------------------------- spend activity

/** The fields every scope's spend activity shares; only the line counts are named per scope. */
interface SpendBucketDto {
  start: string;
  end: string;
  spend: number;
}

interface SpendActivityDtoOf<B extends SpendBucketDto> {
  granularity: SpendActivity["granularity"];
  total: number;
  previousTotal: number;
  averagePerDay: number;
  highestDay?: B | null;
  buckets: B[];
}

function toSpendActivity<B extends SpendBucketDto>(
  dto: SpendActivityDtoOf<B>,
  linesTotal: number,
  linesSpending: (bucket: B) => number,
): SpendActivity {
  const bucket = (b: B): SpendBucket => ({ start: b.start, end: b.end, spend: b.spend, linesSpending: linesSpending(b) });
  return {
    granularity: dto.granularity,
    total: dto.total,
    previousTotal: dto.previousTotal,
    averagePerDay: dto.averagePerDay,
    highestDay: dto.highestDay ? bucket(dto.highestDay) : null,
    linesTotal,
    buckets: dto.buckets.map(bucket),
  };
}

/** /usage-tenants' spend activity, institutions as lines; null when the response has none. */
export function institutionSpendActivity(dto: InstitutionSpendActivityDto | null | undefined): SpendActivity | null {
  return dto ? toSpendActivity(dto, dto.institutionTotal, (b) => b.institutionSpending) : null;
}

/** /usage-applications' spend activity, applications as lines; null when the response has none. */
export function applicationSpendActivity(dto: ApplicationSpendActivityDto | null | undefined): SpendActivity | null {
  return dto ? toSpendActivity(dto, dto.applicationTotal, (b) => b.applicationSpending) : null;
}

/** /usage-application's spend activity, API Keys as lines; null when the response has none. */
export function apiKeySpendActivity(dto: ApiKeySpendActivityDto | null | undefined): SpendActivity | null {
  return dto ? toSpendActivity(dto, dto.apiKeyTotal, (b) => b.apiKeySpending) : null;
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
  activity: InstitutionSpendActivityDto | null | undefined = null,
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
    activity: institutionSpendActivity(activity),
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
  activity: ApplicationSpendActivityDto | null | undefined = null,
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
    activity: applicationSpendActivity(activity),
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
      isCurrent: key.isCurrent ?? key.isActive,
      budget: { allocated: key.allocatedBudget.amount, spent: key.spendBudget.amount },
    };
  });
  return {
    level: "application",
    period: response.period,
    lines,
    byLine,
    periodTotal: sum(response.apiKeys.map((k) => k.periodSpend.amount)),
    activity: apiKeySpendActivity(response.spendActivity),
  };
}
