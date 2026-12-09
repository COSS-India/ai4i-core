/**
 * Usage Dashboard — Budget tab domain rules. Pure functions only (no React,
 * no I/O, no formatting), shared by the hook and the components.
 */
import type { MeteringPeriodEcho } from "../types/metering";
import type {
  ApiStatusCounts,
  BudgetFigures,
  BudgetLine,
  BudgetLines,
  BudgetScope,
  BudgetStatus,
  BudgetStatusCounts,
  LineTierSpend,
  SpendBucket,
  SpendGranularity,
} from "../types/usageBudget";

export type { BudgetStatusCounts } from "../types/usageBudget";

const round1 = (n: number): number => Math.round(n * 10) / 10;

// ---------------------------------------------------------------- scope

/** The scope the Budget tab shows: no institution → platform; an application → its drill-down. */
export function budgetScopeFor(
  tenantId: string | null | undefined,
  applicationId?: string | null,
): BudgetScope {
  if (!tenantId) return { level: "platform" };
  if (applicationId) return { level: "application", tenantId, applicationId };
  return { level: "institution", tenantId };
}

/** Stable string for query keys and placeholder matching. */
export function budgetScopeKey(scope: BudgetScope): string {
  switch (scope.level) {
    case "platform":
      return "platform";
    case "institution":
      return `institution:${scope.tenantId}`;
    case "application":
      return `application:${scope.tenantId}:${scope.applicationId}`;
  }
}

// ---------------------------------------------------------------- status

export function hasBudget(figures: BudgetFigures): figures is BudgetFigures & { allocated: number } {
  return figures.allocated != null && figures.allocated > 0;
}

/**
 * The only budget status rule. No budget → none; ≥100% used → exhausted;
 * ≥ nearingPct (the configured Nearing Exhaustion threshold, % of budget
 * used) → nearing.
 */
export function budgetStatusOf(figures: BudgetFigures, nearingPct: number): BudgetStatus {
  if (!hasBudget(figures)) return "none";
  const usedPct = (figures.spent / figures.allocated) * 100;
  if (usedPct >= 100) return "exhausted";
  if (usedPct >= nearingPct) return "nearing";
  return "within";
}

export interface BudgetUtilisation {
  status: BudgetStatus;
  /** null without a budget. */
  allocated: number | null;
  spent: number;
  /** allocated − spent, never below 0; null without a budget. */
  remaining: number | null;
  /** Spend beyond the budget; 0 unless overspent. */
  overspent: number;
  /**
   * % used and % remaining, one decimal, always adding up to 100; null without
   * a budget. Rounding never contradicts the status: only an exhausted budget
   * shows 100% used, and any spend shows at least 0.1%.
   */
  usedPct: number | null;
  remainingPct: number | null;
}

export function budgetUtilisation(figures: BudgetFigures, nearingPct: number): BudgetUtilisation {
  const status = budgetStatusOf(figures, nearingPct);
  if (!hasBudget(figures)) {
    return {
      status,
      allocated: null,
      spent: figures.spent,
      remaining: null,
      overspent: 0,
      usedPct: null,
      remainingPct: null,
    };
  }
  const { allocated, spent } = figures;
  let usedPct = round1(Math.min(100, (spent / allocated) * 100));
  if (status !== "exhausted") usedPct = Math.min(usedPct, 99.9);
  if (spent > 0) usedPct = Math.max(usedPct, 0.1);
  return {
    status,
    allocated,
    spent,
    remaining: Math.max(0, allocated - spent),
    overspent: Math.max(0, spent - allocated),
    usedPct,
    remainingPct: round1(100 - usedPct),
  };
}

/** Lines per status, for the risk cards. Every status is present. */
export function countByStatus(lines: ReadonlyArray<{ budget: BudgetFigures }>, nearingPct: number): BudgetStatusCounts {
  const counts: BudgetStatusCounts = { exhausted: 0, nearing: 0, within: 0, none: 0 };
  for (const line of lines) counts[budgetStatusOf(line.budget, nearingPct)] += 1;
  return counts;
}

/**
 * Risk counts when the API counts some statuses across every line (All
 * Institutions): Exhausted and No Budget are the API's. No API counts Nearing
 * Exhaustion, so it comes from the lines, which leave out institutions with no
 * usage in the period: one of those that is nearing shows as Within Limit.
 * Within Limit is the rest of the total, so the four always add up to it.
 */
export function riskCounts(api: ApiStatusCounts, total: number, fromLines: BudgetStatusCounts): BudgetStatusCounts {
  const { exhausted, none } = api;
  const withBudget = Math.max(0, total - exhausted - none);
  const nearing = Math.min(fromLines.nearing, withBudget);
  return { exhausted, nearing, within: withBudget - nearing, none };
}

// ---------------------------------------------------------------- table rows

export interface BudgetRow<L extends BudgetLine = BudgetLine> {
  line: L;
  utilisation: BudgetUtilisation;
  /** Spend in the selected period. */
  periodSpend: number;
  /** Institutions only: tiers used in the period, oldest first. Empty otherwise. */
  tiers: LineTierSpend[];
}

/** Each line's lifetime figures with its spend in the period, in API order. */
export function buildBudgetRows<L extends BudgetLine>(data: BudgetLines<L>, nearingPct: number): BudgetRow<L>[] {
  return data.lines.map((line) => {
    const inPeriod = data.byLine[line.id];
    return {
      line,
      utilisation: budgetUtilisation(line.budget, nearingPct),
      periodSpend: inPeriod?.spend ?? 0,
      tiers: inPeriod?.tiers ?? [],
    };
  });
}

export interface BudgetRowFilter {
  search: string;
  status: BudgetStatus | null;
  /** Current tier id; institutions only. */
  tierId: string | null;
}

/** Rows matching the table's search and filters. API Keys also match on the masked key. */
export function filterBudgetRows<L extends BudgetLine>(rows: readonly BudgetRow<L>[], filter: BudgetRowFilter): BudgetRow<L>[] {
  const needle = filter.search.trim().toLowerCase();
  return rows.filter(({ line, utilisation }) => {
    if (filter.status && utilisation.status !== filter.status) return false;
    if (filter.tierId && !(line.kind === "institution" && line.tier?.id === filter.tierId)) return false;
    if (!needle) return true;
    if (line.name.toLowerCase().includes(needle)) return true;
    return line.kind === "apiKey" && line.maskedKey.toLowerCase().includes(needle);
  });
}

/**
 * Sort keys for the budget tables. Lines with no budget sort below every
 * funded line (as −1), so "most used first" never starts with a "—".
 */
export const BUDGET_SORT_ACCESSORS: Record<string, (row: BudgetRow) => string | number> = {
  name: (r) => r.line.name.toLowerCase(),
  tier: (r) => (r.line.kind === "institution" ? (r.line.tier?.name ?? "").toLowerCase() : ""),
  allocated: (r) => r.utilisation.allocated ?? -1,
  util: (r) => r.utilisation.usedPct ?? -1,
  spent: (r) => r.utilisation.spent,
  remaining: (r) => r.utilisation.remaining ?? -1,
  periodSpend: (r) => r.periodSpend,
};

/** Distinct current tiers among institution rows, by name. */
export function tiersOf(rows: readonly BudgetRow[]): { id: string; name: string }[] {
  const byId = new Map<string, string>();
  for (const { line } of rows) {
    if (line.kind === "institution" && line.tier) byId.set(line.tier.id, line.tier.name);
  }
  return [...byId].map(([id, name]) => ({ id, name })).sort((a, b) => a.name.localeCompare(b.name));
}

// ---------------------------------------------------------------- assignment

export interface BudgetAssignment {
  allocated: number;
  /** Σ budgets of the lines (e.g. API Keys) under this entity. */
  assigned: number;
  /** Budget not yet assigned to any line; 0 when over-assigned. */
  unassigned: number;
  /** Lines' budgets beyond the entity's own; 0 unless over-assigned. */
  overAssignedBy: number;
}

/**
 * How much of an entity's budget is handed down to its lines. null when the
 * entity has no budget (there is nothing to assign).
 */
export function budgetAssignment(
  subject: BudgetFigures,
  lines: ReadonlyArray<{ budget: BudgetFigures }>,
): BudgetAssignment | null {
  if (!hasBudget(subject)) return null;
  const assigned = lines.reduce((sum, l) => sum + (hasBudget(l.budget) ? l.budget.allocated : 0), 0);
  return {
    allocated: subject.allocated,
    assigned,
    unassigned: Math.max(0, subject.allocated - assigned),
    overAssignedBy: Math.max(0, assigned - subject.allocated),
  };
}

// ---------------------------------------------------------------- spend activity

const DAY_MS = 86_400_000;

/** IST days in the period, both ends included ("today" is 1). */
export function periodDayCount(period: Pick<MeteringPeriodEcho, "from" | "to">): number {
  const from = Date.parse(`${period.from}T00:00:00Z`);
  const to = Date.parse(`${period.to}T00:00:00Z`);
  if (!Number.isFinite(from) || !Number.isFinite(to) || to < from) return 1;
  return Math.round((to - from) / DAY_MS) + 1;
}

export interface SpendStats {
  /** Spend across all lines in the period. */
  total: number;
  /** Chart bucket size. "day" when the API sends no spend activity. */
  granularity: SpendGranularity;
  /** total ÷ days in the period, whatever the chart's granularity. */
  average: number;
  /** Spend in the previous period of the same length; null when unknown. */
  previousTotal: number | null;
  /** % change against previousTotal, one decimal; null when unknown or the previous period had no spend. */
  changePct: number | null;
  /** The day with the most spend (a day bucket, whatever the chart's granularity); null when unknown or nothing was spent. */
  highest: SpendBucket | null;
  /** Chart data, oldest first; empty when unknown. */
  buckets: SpendBucket[];
  /** Lines in scope for the tooltip's "N of M"; null when unknown. */
  linesTotal: number | null;
}

/** % change from `previous` to `current`; null when there is nothing to compare against. */
export function spendChangePct(current: number, previous: number): number | null {
  if (previous <= 0) return null;
  return round1(((current - previous) / previous) * 100);
}

/**
 * Spending Activity figures. From the API's spend activity when it sends it;
 * otherwise the period total from the lines, averaged per day, with no trend,
 * highest bucket or chart.
 */
export function spendStats(data: Pick<BudgetLines, "period" | "periodTotal" | "activity">): SpendStats {
  const { activity } = data;
  if (!activity) {
    const dayCount = periodDayCount(data.period);
    return {
      total: data.periodTotal,
      granularity: "day",
      average: data.periodTotal / dayCount,
      previousTotal: null,
      changePct: null,
      highest: null,
      buckets: [],
      linesTotal: null,
    };
  }
  const highest = activity.highestBucket;
  return {
    total: activity.total,
    granularity: activity.granularity,
    average: activity.averagePerBucket,
    previousTotal: activity.previousTotal,
    changePct: spendChangePct(activity.total, activity.previousTotal),
    highest: highest && highest.spend > 0 ? highest : null,
    buckets: activity.buckets,
    linesTotal: activity.linesTotal,
  };
}
