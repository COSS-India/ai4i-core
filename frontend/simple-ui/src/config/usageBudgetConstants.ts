/**
 * Usage Dashboard — Budget tab. Rules, settings, colours and UI copy.
 * "Institution" wording always comes from INSTITUTION / INSTITUTIONS.
 */
import { INSTITUTION, INSTITUTIONS } from "./constants";
import type { BudgetLevel, BudgetStatus, SpendGranularity } from "../types/usageBudget";

const institution = INSTITUTION.toLowerCase();
const institutions = INSTITUTIONS.toLowerCase();

/** Copy that changes with what the table lists at each level. */
export interface BudgetLevelCopy {
  /** "Institution" — table's first column. */
  line: string;
  /** "institution" / "institutions" — running text ("X of N institutions"). */
  lineOne: string;
  lineMany: string;
  riskTitle: string;
  tableTitle: string;
  searchPlaceholder: string;
  noMatchTitle: string;
  emptyMessage: string;
}

export const USAGE_BUDGET = {
  /** Cards, the stacked bar and the status filter always list statuses in this order. */
  STATUS_ORDER: ["exhausted", "nearing", "within", "none"] as const satisfies readonly BudgetStatus[],
  /** Statuses with a coloured utilisation bar: the table's legend. No Budget has no bar. */
  LEGEND_STATUSES: ["exhausted", "nearing", "within"] as const satisfies readonly BudgetStatus[],
  STATUS_LABELS: {
    exhausted: "Exhausted",
    nearing: "Nearing Exhaustion",
    within: "Within Limit",
    none: "No Budget",
  } as const satisfies Record<BudgetStatus, string>,
  /** nearingPct: the configured Nearing Exhaustion threshold (% of budget used). */
  STATUS_DESCRIPTIONS: {
    exhausted: () => "100% or more of budget used",
    nearing: (nearingPct: number) => `${nearingPct}% to below 100% of budget used`,
    within: (nearingPct: number) => `Below ${nearingPct}% of budget used`,
    none: () => "No current budget",
  } as const satisfies Record<BudgetStatus, (nearingPct: number) => string>,
  QUERY: {
    SUMMARY: "budget-v2-summary",
    LINES: "budget-v2-lines",
  },
  TABLE: {
    PAGE_SIZE: 10,
    PAGE_SIZE_OPTIONS: [10, 25, 50] as const,
    STATUS_FILTER_ALL: "all",
    TIER_FILTER_ALL: "all",
  },
  COLORS: {
    /** Bar / marker colour per status. */
    STATUS: {
      exhausted: "#E53E3E",
      nearing: "#D69E2E",
      within: "#2A67D6",
      none: "#CBD5E0",
    } as const satisfies Record<BudgetStatus, string>,
    /** Text colour of a status label (AA on white). */
    STATUS_TEXT: {
      exhausted: "#C53030",
      nearing: "#975A16",
      within: "#4A5568",
      none: "#64748B",
    } as const satisfies Record<BudgetStatus, string>,
    /** Risk tile tint and border per status. */
    TILE: {
      exhausted: { bg: "#FEF2F2", border: "#FBD5D5", hover: "#FDE8E8", value: "#C53030" },
      nearing: { bg: "#FFFAEB", border: "#F6E3B4", hover: "#FEF3D6", value: "#975A16" },
      within: { bg: "#FFFFFF", border: "#E2E8F0", hover: "#F8FAFC", value: "#0F172A" },
      none: { bg: "#FFFFFF", border: "#E2E8F0", hover: "#F8FAFC", value: "#0F172A" },
    } as const satisfies Record<BudgetStatus, { bg: string; border: string; hover: string; value: string }>,
    /** The same tiles in dark mode, as theme tokens. */
    TILE_DARK: {
      exhausted: { bg: "red.50", border: "red.100", hover: "red.100", value: "red.800" },
      nearing: { bg: "yellow.50", border: "yellow.100", hover: "yellow.100", value: "yellow.800" },
      within: { bg: "surface", border: "ink.200", hover: "ink.50", value: "ink.800" },
      none: { bg: "surface", border: "ink.200", hover: "ink.50", value: "ink.800" },
    } as const satisfies Record<BudgetStatus, { bg: string; border: string; hover: string; value: string }>,
    SPENT: "#2A67D6",
    REMAINING: "#A9C3EE",
    TRACK: "#E4E7EC",
    /** Unfilled part of a table utilisation bar, tinted by status. */
    TRACK_BY_STATUS: {
      exhausted: "#F8CCCA",
      nearing: "#F5E6BD",
      within: "#C7D7F3",
      none: "#E4E7EC",
    } as const satisfies Record<BudgetStatus, string>,
    /** Dark-mode counterparts, as theme tokens, of STATUS_TEXT, TRACK and TRACK_BY_STATUS. */
    STATUS_TEXT_DARK: { exhausted: "red.300", nearing: "yellow.300", within: "ink.600", none: "ink.500" } as const satisfies Record<
      BudgetStatus,
      string
    >,
    TRACK_DARK: "ink.100",
    TRACK_BY_STATUS_DARK: { exhausted: "red.100", nearing: "yellow.100", within: "blue.100", none: "ink.100" } as const satisfies Record<
      BudgetStatus,
      string
    >,
    ZERO_TILE_VALUE: "#94A3B8",
    ACTIVE_RING: "#2A67D6",
  },
  COPY: {
    TAB_TITLE: "Budget",
    OVERVIEW_TITLE: "Budget Overview",
    OVERVIEW_TIP: "Current balances. Not affected by the selected period.",
    TOTAL_ALLOCATED: "Total Allocated Budget",
    ALLOCATED: "Allocated Budget",
    SPENT_TO_DATE: "Spent to Date",
    REMAINING: "Remaining Budget",
    USED_SUFFIX: "used",
    REMAINING_SUFFIX: "remaining",
    OVERSPENT_BY: "Overspent by",
    NO_BUDGET_NOTE: (name: string) => `No budget is allocated to ${name}.`,
    ACROSS_ALL: (count: string) => `Across all ${count} ${institutions}`,
    SPEND_TITLE: "Spending Activity",
    SPEND_TOTAL: "Total Spend in Period",
    /** Always per day: the API averages per day and picks the highest day, whatever the chart's buckets. */
    SPEND_AVERAGE: "Average per day",
    SPEND_HIGHEST: "Highest day",
    /** Change line: "↑ 25% · Prev ₹32,000"; the arrow is read out as up / down. */
    SPEND_UP: "Up",
    SPEND_DOWN: "Down",
    SPEND_PREV: (amount: string) => `Prev ${amount}`,
    /** Highest day: "₹2,004 on 17 Nov". */
    SPEND_HIGHEST_ON: (date: string) => `on ${date}`,
    SPEND_PREVIOUS_TIP: (amount: string) => `Previous period of the same length: ${amount}`,
    SPEND_NO_PREVIOUS: "No spend in the previous period",
    SPEND_CHART_LABEL: (unit: SpendGranularity) => `Spend per ${unit} in the selected period`,
    SPEND_COL_WHEN: "Period",
    SPEND_COL_SPEND: "Spend",
    SPEND_COL_LINES: "Spending",
    /** Tooltip / table: "3 of 6 institutions spending". */
    SPEND_LINES_SPENDING: (count: string, total: string | null, noun: string) =>
      total == null ? `${count} ${noun} spending` : `${count} of ${total} ${noun} spending`,
    SPEND_EMPTY: "No spend in this period.",
    VIEW_IN_TABLE: "View in table ›",
    SHOWING_STATUS: "Showing in table",
    COUNT_OF: (count: string, total: string, noun: string) => `${count} of ${total} ${noun}`,
    COL_TIER: "Tier",
    COL_ALLOCATED: "Allocated",
    COL_ALLOCATED_BUDGET: "Allocated Budget",
    COL_USED_REMAINING: "Budget Used and Remaining",
    COL_SPENT: "Spent to Date",
    COL_REMAINING: "Remaining Budget",
    COL_STATUS: "Budget Status",
    COL_PERIOD_SPEND: "Spend in Period",
    COL_PERIOD_SPEND_TIP: "Spend in the selected period. The other figures are current balances.",
    TIERS_IN_PERIOD: (n: number) => `${n} tiers`,
    TIERS_TOGGLE_LABEL: (name: string) => `Show tiers in this period for ${name}`,
    CURRENT_TIER: "Current",
    STATUS_FILTER: "Budget Status",
    STATUS_FILTER_ALL: "All Budget Statuses",
    TIER_FILTER: "Tier",
    TIER_FILTER_ALL: "All Tiers",
    NO_MATCH_HINT: "Try a different search term or filter.",
    KEY_INACTIVE: "Inactive",
    KEY_SECRETS_NOTE: "Key secrets are never displayed",
    KEYS_ASSIGNED: (assigned: string, allocated: string, unassigned: string) =>
      `${assigned} of ${allocated} assigned to API Keys · ${unassigned} not yet assigned`,
    KEYS_ASSIGNED_TIP: "Share of the application budget assigned to its API Keys. Budget not yet assigned cannot be used by any API Key.",
    KEYS_OVER_ASSIGNED: (over: string) =>
      `API Key budgets exceed the application budget by ${over}. Keys may be blocked before their own budgets run out.`,
    NO_KEYS: "This application has no API Keys.",
    BREADCRUMB_LABEL: "Breadcrumb",
    BACK: "‹ Back",
    ERROR_TITLE: "Budget could not be loaded.",
    NO_INSTITUTION: `Your ${institution} could not be identified from your sign-in, so its budget can't be shown. Sign out and sign in again; if this keeps happening, contact your Adopter Admin.`,
    RETRY: "Try again",
  },
  LEVEL_COPY: {
    platform: {
      line: INSTITUTION,
      lineOne: institution,
      lineMany: institutions,
      riskTitle: `${INSTITUTION} Budget Risk`,
      tableTitle: `Budget Utilisation by ${INSTITUTION}`,
      searchPlaceholder: `Search ${institutions}`,
      noMatchTitle: `No ${institutions} match these filters`,
      emptyMessage: `No ${institutions} yet.`,
    },
    institution: {
      line: "Application",
      lineOne: "application",
      lineMany: "applications",
      riskTitle: "Application Budget Risk",
      tableTitle: "Budget Utilisation by Application",
      searchPlaceholder: "Search applications",
      noMatchTitle: "No applications match these filters",
      emptyMessage: `This ${institution} has no applications.`,
    },
    application: {
      line: "API Key",
      lineOne: "API Key",
      lineMany: "API Keys",
      riskTitle: "API Key Budget Risk",
      tableTitle: "API Key Budgets",
      searchPlaceholder: "Search API Keys",
      noMatchTitle: "No API Keys match these filters",
      emptyMessage: "This application has no API Keys.",
    },
  } as const satisfies Record<BudgetLevel, BudgetLevelCopy>,
} as const;
