/**
 * Usage Dashboard — Institution Admin Overview tab. Settings and UI copy.
 */
import { INSTITUTION } from "./constants";

const institution = INSTITUTION.toLowerCase();

export const INSTITUTION_OVERVIEW = {
  QUERY: {
    OVERVIEW: "institution-overview",
  },
  /**
   * The overview API is not built yet: the tab reads mock data and says so.
   * Set to false once useInstitutionOverview calls the real endpoint.
   */
  USES_SAMPLE_DATA: true,
  /** Quota share at which a task type counts as exhausted. */
  EXHAUSTED_FRACTION: 1,
  COLORS: {
    BAND_BG: "#EEF3FB",
    BAND_BORDER: "#D3E0F5",
    SUCCESS_TEXT: "green.600",
    FAILED_TEXT: "red.600",
    SERVED: {
      SUCCESSFUL_PRIMARY: "#22A559",
      SUCCESSFUL_FALLBACK: "#9AE6B4",
      FAILED_FALLBACK: "#FEB2B2",
      FAILED_PRIMARY: "#E53E3E",
    },
    QUOTA: {
      within: { bar: "#2A67D6", track: "#C7D7F3", tileBg: "white", tileBorder: "gray.200", text: "gray.800" },
      nearing: { bar: "#D69E2E", track: "#F5E6BD", tileBg: "#FFFAEB", tileBorder: "#F6E3B4", text: "#975A16" },
      exhausted: { bar: "#E53E3E", track: "#F8CCCA", tileBg: "#FEF2F2", tileBorder: "#FBD5D5", text: "#C53030" },
      unused: { bar: "#2A67D6", track: "#E2E8F0", tileBg: "gray.50", tileBorder: "gray.200", text: "gray.500" },
    },
    ALERT: {
      nearing: { bg: "#FFFAEB", border: "#F6E3B4", text: "#744210" },
      exhausted: { bg: "#FEF2F2", border: "#FBD5D5", text: "#9B2C2C" },
    },
    TIER_TAG: { color: "#9C4221", bg: "#FDF2EA", border: "#F6D7B5" },
  },
  COPY: {
    SAMPLE_DATA_NOTE: "Preview with sample data. Figures will come from the usage API once it is available.",
    // KPI band
    REQUEST_ACTIVITY: "Request Activity",
    REQUEST_OUTCOMES: "Request Outcomes",
    TOTAL_REQUESTS: "Total Requests",
    TOTAL_REQUESTS_TIP: `All requests from your ${institution}'s applications in the selected period.`,
    AVG_RPS: "Average Requests/sec",
    AVG_RPS_TIP: "Average requests per second across the selected period.",
    SUCCESSFUL: "Successful",
    SUCCESSFUL_TIP: "Requests that completed successfully.",
    FAILED: "Failed",
    FAILED_TIP: "Requests that did not complete.",
    FALLBACK: "Fallback Requests",
    FALLBACK_TIP:
      "Requests where the fallback model was used, each counted once. A subset of Total Requests, not a separate outcome. A higher rate is not by itself a failure.",
    OF_TOTAL: (pct: string) => `${pct} of total`,
    PREV: (value: string) => `Prev ${value}`,
    NO_CHANGE: "No change",
    NEW_ACTIVITY: "New activity",
    NO_COMPARISON: "Comparison unavailable",
    // How requests were served
    SERVED_TITLE: "How requests were served",
    SERVED_PRIMARY: "Primary model",
    SERVED_FALLBACK: "After fallback",
    SERVED_SUCCESSFUL_PRIMARY: "Successful on primary model",
    SERVED_SUCCESSFUL_FALLBACK: "Successful after fallback",
    SERVED_FAILED_FALLBACK: "Failed after fallback",
    SERVED_FAILED_PRIMARY: "Failed on primary model",
    // Request Volume & Health
    VOLUME_SUBTITLE: (granularity: string, range: string) => `${granularity} requests by outcome · ${range}`,
    GRANULARITY: { "1h": "Hourly", "1d": "Daily", "1w": "Weekly" } as const,
    VOLUME_SUMMARY_NOUN: (count: number) => (count === 1 ? "request" : "requests"),
    PCT_SUCCESSFUL: (pct: string) => `${pct} successful`,
    PCT_FAILED: (pct: string) => `${pct} failed`,
    NO_REQUESTS: "No requests in this period",
    // Monthly quota
    QUOTA_TITLE: "Monthly Quota Utilisation",
    QUOTA_META: (month: string, resets: string) => `${month} · resets ${resets} · not affected by the date filter`,
    TIER_TIP: `Quotas come from the ${institution}'s current tier.`,
    QUOTA_LABEL: "Quota",
    USED: "used",
    REMAINING: "remaining",
    NOT_USED_YET: "Not used yet",
    STATUS: {
      within: "Within Limit",
      nearing: "Nearing Exhaustion",
      exhausted: "Exhausted",
    },
    ALERT_EXHAUSTED: (tasks: string) => `${tasks} quota exhausted.`,
    /** Follows the bold task names: "LLM and NMT nearing exhaustion." */
    ALERT_NEARING: "nearing exhaustion.",
    ALERT_TAIL: (resets: string) => `Requests for an exhausted task type may be blocked until the quota resets on ${resets}.`,
  },
} as const;

export type QuotaStatus = "within" | "nearing" | "exhausted" | "unused";
