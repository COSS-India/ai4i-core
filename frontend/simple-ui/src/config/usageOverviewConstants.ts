import { INSTITUTION } from "./constants";

/** Usage Dashboard — Institution Admin's Overview tab: copy and colours. */
export const USAGE_OVERVIEW = {
  PANELS: {
    ACTIVITY: "Request Activity",
    OUTCOMES: "Request Outcomes",
  },
  KPI: {
    TOTAL_REQUESTS: "Total Requests",
    AVG_RPS: "Average Requests/sec",
    SUCCESSFUL: "Successful",
    FAILED: "Failed",
    FALLBACK_REQUESTS: "Fallback Requests",
    OF_TOTAL: "of total",
    PREV: "Prev",
  },
  TOOLTIPS: {
    TOTAL_REQUESTS: `AI Model requests from this ${INSTITUTION.toLowerCase()} in the selected period.`,
    AVG_RPS: "Total Requests divided by the number of seconds in the selected period.",
    SUCCESSFUL: "Requests that completed successfully in the selected period.",
    FAILED: "Requests that did not complete successfully in the selected period.",
    FALLBACK_REQUESTS:
      "Requests routed to a fallback model, each counted once however many fallback attempts it took. Part of Total Requests, not added to it.",
  },
  SERVED: {
    TITLE: "How requests were served",
    PRIMARY: "Primary model",
    AFTER_FALLBACK: "After fallback",
    SUCCESSFUL: "Successful",
    FAILED: "Failed",
    NO_REQUESTS: "No requests in this period",
    SEGMENTS: {
      SUCCESSFUL_PRIMARY: "Successful on primary model",
      SUCCESSFUL_FALLBACK: "Successful after fallback",
      FAILED_FALLBACK: "Failed after fallback",
      FAILED_PRIMARY: "Failed on primary model",
    },
  },
  QUOTA: {
    TITLE: "Monthly Quota Utilisation",
    TIER_TIP: `Quotas come from the ${INSTITUTION.toLowerCase()}'s current Tier.`,
    TIER_SELECT_LABEL: "Tier",
    CURRENT_SUFFIX: " (current)",
    NO_CURRENT_TIER: "No current Tier",
    EARLIER_TIER_NOTE:
      "An earlier Tier this month. Its quota no longer applies: new requests count against the current Tier. Only task types used under it are shown.",
    /** The same note when the institution has no Tier now. */
    EARLIER_TIER_NOTE_NO_CURRENT: `An earlier Tier this month. Its quota no longer applies: no Tier is assigned to this ${INSTITUTION.toLowerCase()} now. Only task types used under it are shown.`,
    META: (month: string, resetDate: string) =>
      `${month} · Resets ${resetDate} · Not affected by the selected period`,
    QUOTA: "Quota",
    USED: "used",
    REMAINING: "remaining",
    LEGEND_LABEL: "Quota status legend",
    STATUS: {
      exhausted: "Exhausted",
      nearing: "Nearing Exhaustion",
      within: "Within Limit",
      unused: "Not used yet",
    },
    NO_TIER: `No Tier is assigned to this ${INSTITUTION.toLowerCase()}, so there is no monthly quota.`,
    NO_QUOTAS: "The current Tier sets no monthly quotas.",
    LOAD_FAILED: "Monthly quota could not be loaded.",
  },
  ALERT: {
    EXHAUSTED: (names: string) => `${names} quota exhausted.`,
    NEARING: (names: string, alsoExhausted: boolean) =>
      alsoExhausted ? `${names} nearing exhaustion.` : `${names} quota nearing exhaustion.`,
    BLOCKED: (resetDate: string) =>
      `Requests for an exhausted task type may be blocked until the quota resets on ${resetDate}.`,
    RESETS: (resetDate: string) => `The quota resets on ${resetDate}.`,
  },
  /** % of a quota used from which it is Nearing Exhaustion. */
  QUOTA_NEARING_PCT: 80,
  COLORS: {
    SUCCESSFUL_PRIMARY: "green.500",
    SUCCESSFUL_FALLBACK: "green.200",
    FAILED_FALLBACK: "red.200",
    FAILED_PRIMARY: "red.500",
    /** Same bar colours as the Budget tab (usageSpendHelpers). */
    QUOTA: {
      exhausted: { bar: "#c0392b", track: "#F8CCCA", border: "red.200", bg: "red.50", text: "red.600" },
      nearing: { bar: "#b8720a", track: "#F5E6BD", border: "orange.200", bg: "orange.50", text: "orange.600" },
      within: { bar: "#2a67d6", track: "#C7D7F3", border: "gray.200", bg: "white", text: "blue.600" },
      unused: { bar: "#2a67d6", track: "#EDF2F7", border: "gray.200", bg: "white", text: "gray.500" },
    },
  },
} as const;
