import type { BudgetStatus } from "../types/applicationUsage";

/** Display order of the Budget Statuses (most at risk first). */
export const BUDGET_STATUSES: readonly BudgetStatus[] = [
  "EXHAUSTED",
  "NEARING_EXHAUSTION",
  "WITHIN_LIMIT",
  "NO_BUDGET",
];

export const BUDGET_STATUS_LABEL: Record<BudgetStatus, string> = {
  EXHAUSTED: "Exhausted",
  NEARING_EXHAUSTION: "Nearing Exhaustion",
  WITHIN_LIMIT: "Within Limit",
  NO_BUDGET: "No Budget",
};

export const BUDGET_STATUS_COLOR: Record<BudgetStatus, string> = {
  EXHAUSTED: "red",
  NEARING_EXHAUSTION: "orange",
  WITHIN_LIMIT: "green",
  NO_BUDGET: "gray",
};

/** The rule behind each status, from the Nearing Exhaustion threshold. */
export function budgetStatusRule(status: BudgetStatus, nearingPct: number): string {
  switch (status) {
    case "EXHAUSTED":
      return "100% of budget used";
    case "NEARING_EXHAUSTION":
      return `${nearingPct}% to below 100% of budget used`;
    case "WITHIN_LIMIT":
      return `Below ${nearingPct}% of budget used`;
    case "NO_BUDGET":
      return "No budget allocated";
  }
}
