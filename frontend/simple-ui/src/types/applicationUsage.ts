/**
 * Metering Dashboard — Application Usage (US6 / AI4IDS-2894). Allocated, spend
 * and remaining budget are lifetime figures; `periodSpend` is for the period.
 */
import type { MeteringPeriod, MeteringPeriodEcho } from "./metering";

export interface MoneyPercent {
  amount: number;
  percentage: number;
}

export interface ApplicationUsageSummary {
  period: MeteringPeriodEcho;
  totalApplications: number;
  allocatedBudget: MoneyPercent;
  spendBudget: MoneyPercent;
  remainingBudget: MoneyPercent;
  /** Spend across all applications in the period; % of the institution budget. */
  periodSpend: MoneyPercent;
  /** Always "lifetime"; describes `spendBudget` / `remainingBudget`. */
  billingPeriod: string;
}

export interface ApplicationUsageListItem {
  applicationId: number;
  name: string;
  domain: string | null;
  allocatedBudget: MoneyPercent;
  spendBudget: MoneyPercent;
  remainingBudget: MoneyPercent;
  /** Spend in the period; % of this application's allocation. */
  periodSpend: MoneyPercent;
}

export interface ApplicationUsageListResponse {
  period: MeteringPeriodEcho;
  data: ApplicationUsageListItem[];
  total: number;
}

export type BudgetStatus = "EXHAUSTED" | "NEARING_EXHAUSTION" | "WITHIN_LIMIT" | "NO_BUDGET";

/** Lifetime spend against a budget. Nulls: no budget (percentages also when it is 0). */
export interface BudgetFigures {
  allocated: number | null;
  spent: number;
  remaining: number | null;
  usedPct: number | null;
  remainingPct: number | null;
  status: BudgetStatus;
}

export interface ApiKeyUsageItem {
  keyId: number;
  keyName: string;
  maskedKey: string;
  isActive: boolean;
  budget: BudgetFigures;
  /** Spend in the period. */
  periodSpend: number;
}

export interface ApplicationUsageDetail {
  period: MeteringPeriodEcho;
  applicationId: number;
  applicationName: string;
  domain: string | null;
  budget: BudgetFigures;
  /** Null when the application has no budget. */
  keyAllocation: { assigned: number; unassigned: number } | null;
  apiKeys: ApiKeyUsageItem[];
}

export type SpendGranularity = "hour" | "day" | "week";

export interface SpendBucket {
  start: string;
  end: string;
  spend: number;
  apiKeysSpending: number;
}

export interface SpendActivity {
  period: MeteringPeriodEcho;
  granularity: SpendGranularity;
  total: number;
  previousTotal: number;
  changePct: number | null;
  averagePerDay: number;
  highestDay: { date: string; amount: number } | null;
  apiKeysTotal: number;
  buckets: SpendBucket[];
}

export interface ApplicationUsageListParams {
  tenantId: string;
  /** Omitted outside the Usage Dashboard, where only the lifetime figures are read. */
  period?: MeteringPeriod;
  sortOrder?: "asc" | "desc";
  limit?: number;
  offset?: number;
}
