/**
 * Usage Dashboard — Applications tab and application drill-down. Settings and
 * UI copy. "Institution" wording always comes from INSTITUTION / INSTITUTIONS.
 */
import { INSTITUTION, INSTITUTIONS } from "./constants";
import type { ApiKeyBudgetStatus, ApplicationShowFilter } from "../types/applicationUsage";
import type { BudgetStatus } from "../types/usageBudget";

const institution = INSTITUTION.toLowerCase();
const institutions = INSTITUTIONS.toLowerCase();

/** Request Activity filter on the API Key Performance table. */
export type ApiKeyActivityFilter = "all" | "with" | "without";

export const USAGE_APPLICATIONS = {
  QUERY: {
    SUMMARY: "usage-applications-summary",
    LIST: "usage-applications",
    TOP: "usage-applications-top",
    ACTIVITY: "usage-applications-activity",
    DETAIL: "usage-application",
    DETAIL_OVERVIEW: "usage-application-overview",
  },
  /**
   * tenant_id for every institution on /usage-applications-summary and
   * /usage-applications (Adopter Admin). /metering/overview has no such value:
   * it leaves tenant_id out instead.
   */
  ALL_INSTITUTIONS_TENANT_ID: "all",
  /** The API sends an API Key's last 4 characters; shown as ak_••••945d. */
  MASKED_KEY_PREFIX: "ak_••••",
  TOP_N_OPTIONS: [5, 10] as const,
  DEFAULT_TOP_N: 5 as const,
  TABLE: {
    PAGE_SIZE: 10,
    PAGE_SIZE_OPTIONS: [10, 25, 50] as const,
    SEARCH_DEBOUNCE_MS: 300,
    DEFAULT_SORT: { key: "requests", direction: "desc" } as const,
  },
  SHOW_OPTIONS: [
    { value: "all", label: "All Applications" },
    { value: "with_requests", label: "With Requests" },
    { value: "without_requests", label: "Without Requests" },
    { value: "only_failed", label: "Only Failed Requests" },
  ] as const satisfies readonly { value: ApplicationShowFilter; label: string }[],
  KEY_ACTIVITY_OPTIONS: [
    { value: "all", label: "All API Keys" },
    { value: "with", label: "With Requests" },
    { value: "without", label: "Without Requests" },
  ] as const satisfies readonly { value: ApiKeyActivityFilter; label: string }[],
  /** The API's budget status → the Budget tab's status (same labels and colours). */
  BUDGET_STATUS: {
    NO_BUDGET: "none",
    WITHIN_LIMIT: "within",
    NEARING_EXHAUSTION: "nearing",
    EXHAUSTED: "exhausted",
  } as const satisfies Record<ApiKeyBudgetStatus, BudgetStatus>,
  COLORS: {
    ACTIVITY_BAR: "#2A67D6",
    TOP_BAR: "#7A9CD8",
    SUCCESS: "#2F855A",
    FAILED: "#C53030",
    HEALTH_SUCCESS: "#4ADE80",
    HEALTH_FAILED: "#F87171",
    TRACK: "#EDF2F7",
  },
  COPY: {
    TAB_TITLE: "Applications",
    ERROR_TITLE: "Applications could not be loaded.",
    DETAIL_ERROR_TITLE: "This application could not be loaded.",
    RETRY: "Try again",
    NO_INSTITUTION: `Your ${institution} could not be identified from your sign-in, so its applications can't be shown. Sign out and sign in again; if this keeps happening, contact your Adopter Admin.`,

    // KPIs
    KPI_TITLE: "Application Utilisation",
    TOTAL_APPLICATIONS: "Total Applications",
    TOTAL_APPLICATIONS_TIP: "Applications registered now. Not affected by the date range.",
    ACROSS_INSTITUTIONS: (n: string, one: boolean) => `Across ${n} ${one ? institution : institutions}`,
    CURRENTLY_REGISTERED: "Currently registered",
    ACTIVE_APPLICATIONS: "Active Applications",
    ACTIVE_APPLICATIONS_TIP:
      "Applications with at least one request (successful or failed) in the selected period. Applications created after the period are left out. Not a lifecycle status.",
    ACTIVE_OF_ALL: (pct: string) => `${pct} of applications`,
    ACTIVE_OF_ELIGIBLE: (pct: string, outOf: string) => `${pct} of ${outOf} applications in this period`,
    NO_APPLICATIONS_YET: "No applications yet",

    // Applications with Requests chart
    ACTIVITY_TITLE: "Applications with Requests",
    ACTIVITY_SUBTITLE: (unit: string) => `Applications with at least one request, by ${unit}`,
    ACTIVITY_EMPTY: "No application activity in this period",
    ACTIVITY_TIP_COUNT: "Applications with requests",
    ACTIVITY_Y_AXIS: "Applications",
    PARTIAL: "partial",
    PARTIAL_NOTE: "The last bar covers only part of its period.",
    STEP_UNIT: { "1h": "hour", "1d": "day", "1w": "week" } as const,

    // Top Applications
    TOP_TITLE: "Top Applications by Requests",
    TOP_EMPTY: "No requests in this period",
    TOP_TOGGLE_LABEL: "Number of applications to show",
    TOP_OPTION: (n: number) => `Top ${n}`,

    // Applications table
    TABLE_TITLE: "Applications",
    TABLE_SUBTITLE: "Select an application to see its request performance and API Keys",
    SEARCH_ONE: "Search applications",
    SEARCH_ALL: `Search applications or ${institutions}`,
    SHOW_FILTER: "Show",
    COL_APPLICATION: "Application",
    COL_INSTITUTION: INSTITUTION,
    COL_REQUESTS: "Total Requests",
    COL_REQUESTS_TIP_ONE: `Requests in the selected period, and their share of all the ${institution}'s requests.`,
    COL_REQUESTS_TIP_ALL: `Requests in the selected period, and their share of all requests across ${institutions}.`,
    COL_HEALTH: "Request Health",
    COL_HEALTH_TIP: "Successful and failed requests in the selected period, as % of the application's requests.",
    COL_FALLBACK: "Fallback Requests",
    COL_FALLBACK_TIP:
      "Requests that triggered a fallback service, each counted once. A subset of Total Requests, not a separate outcome. A higher rate is not by itself a failure.",
    COL_FALLBACK_RATE: "Fallback Rate",
    COL_FALLBACK_RATE_TIP: "Fallback Requests as % of the application's requests in the selected period.",
    OF_INSTITUTION_REQUESTS: `of ${institution} requests`,
    OF_TOTAL: "of total",
    NO_REQUESTS: "No requests in this period",
    TAG_CREATED_AFTER: "Created after period",
    TAG_ONLY_FAILED: "Only failed requests",
    OPEN_APPLICATION: (name: string) => `Open ${name}`,
    EMPTY_ONE: `This ${institution} has no applications yet.`,
    EMPTY_ALL: "No applications have been registered yet.",
    NO_MATCH: "No applications match these filters. Try a different search term or filter.",
    LOADING: "Loading applications…",
    SUCCESSFUL: "successful",
    FAILED: "failed",

    // Drill-down
    BREADCRUMB_ROOT: "Applications",
    PERFORMANCE_TITLE: "Request Performance",
    KPI_TOTAL_REQUESTS: "Total Requests",
    KPI_TOTAL_REQUESTS_TIP: `Requests from this application in the selected period, and their share of the ${institution}'s requests.`,
    KPI_OF_INSTITUTION: (pct: string) => `${pct} of ${institution} requests`,
    KPI_SUCCESSFUL: "Successful Requests",
    KPI_SUCCESSFUL_TIP: "Requests from this application that completed successfully.",
    KPI_OF_TOTAL: (pct: string) => `${pct} of total`,
    KPI_ACTIVE_KEYS: "Active API Keys",
    KPI_ACTIVE_KEYS_TIP:
      "Current API Keys (not revoked or expired) with at least one request in the selected period. Not a lifecycle status.",
    KPI_OF_KEYS: (pct: string, outOf: string) => `${pct} of ${outOf} API Keys`,
    KPI_NO_KEYS: "No current API Keys",
    KPI_FALLBACK: "Fallback Requests",
    KPI_FALLBACK_TIP:
      "Requests that triggered a fallback service, each counted once. A higher rate is not by itself a failure.",
    KPI_FALLBACK_RATE: (pct: string) => `${pct} fallback rate`,
    PREV: (value: string) => `Prev ${value}`,
    REQUEST_ACTIVITY_TITLE: "Request Activity",
    REQUEST_ACTIVITY_SUBTITLE: "Requests from this application by outcome",
    REQUEST_ACTIVITY_EMPTY: "No requests from this application in this period",

    // API Key Performance
    KEYS_TITLE: "API Key Performance",
    KEYS_USED: (count: string, outOf: string) => `${count} of ${outOf} current API Keys recorded requests in the selected period.`,
    KEYS_NONE: "This application has no current API Keys.",
    /** Revoked or expired keys listed because they were used in the period. */
    KEYS_NON_CURRENT: (count: number, kind: "revoked" | "expired" | "mixed") => {
      const what = kind === "mixed" ? "revoked or expired" : kind;
      return count === 1
        ? `1 ${what} API Key with requests or spend in the selected period is listed below.`
        : `${count} ${what} API Keys with requests or spend in the selected period are listed below.`;
    },
    KEYS_SEARCH: "Search API Keys",
    KEYS_ACTIVITY_FILTER: "Request Activity",
    KEYS_STATUS_FILTER: "Budget Status",
    KEYS_STATUS_ALL: "All Budget Statuses",
    KEYS_NO_MATCH: "No API Keys match these filters. Try a different search term or filter.",
    COL_API_KEY: "API Key",
    COL_KEY_REQUESTS_TIP: "Requests in the selected period, and their share of the application's requests.",
    COL_BUDGET_STATUS: "Budget Status",
    COL_BUDGET_STATUS_TIP: "Current state, from all-time spend against the key's allocation. Not affected by the date range.",
    OF_APPLICATION_REQUESTS: "of application requests",
    BUDGET_SPENT_OF: (spent: string, allocated: string) => `${spent} of ${allocated}`,
    BUDGET_LEFT: (remaining: string) => `${remaining} left`,
  },
};
