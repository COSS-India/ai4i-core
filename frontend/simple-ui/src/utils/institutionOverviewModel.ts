/** Usage Dashboard — Institution Admin Overview tab. Pure derivations for display. */
import { INSTITUTION_OVERVIEW, type QuotaStatus } from "../config/institutionOverviewConstants";
import type { OverviewFigure, TaskQuota } from "../types/institutionOverview";
import { formatPct } from "./usageBudgetFormat";

const { COPY } = INSTITUTION_OVERVIEW;

export interface FigureTrend {
  /** "↑ 12.3%", "No change", "New activity" or "Comparison unavailable". */
  text: string;
  /** Sign of the change: 1 up, -1 down, 0 none or unknown. */
  direction: 1 | -1 | 0;
  /** "Prev 1,234", or null without a previous period. */
  previous: string | null;
}

/** Change against the previous period, with the previous value formatted by `format`. */
export function figureTrend(fig: OverviewFigure, format: (n: number) => string): FigureTrend {
  if (fig.previous == null) return { text: COPY.NO_COMPARISON, direction: 0, previous: null };
  const previous = COPY.PREV(format(fig.previous));
  if (fig.value === fig.previous) return { text: COPY.NO_CHANGE, direction: 0, previous };
  if (fig.previous === 0) return { text: COPY.NEW_ACTIVITY, direction: 1, previous };
  const pct = ((fig.value - fig.previous) / fig.previous) * 100;
  const direction = pct > 0 ? 1 : -1;
  return { text: `${direction > 0 ? "↑" : "↓"} ${formatPct(Math.abs(pct))}`, direction, previous };
}

/** `part` as a % of `whole`, or null when `whole` is 0. */
export function shareOf(part: number, whole: number): number | null {
  return whole > 0 ? (part / whole) * 100 : null;
}

/** Requests per second: "0.42", "<0.01", "0". */
export function formatRps(n: number): string {
  if (n === 0) return "0";
  if (n < 0.01) return "<0.01";
  return n.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

/** A task type's quota state; `nearingPct` is the Nearing Exhaustion threshold (e.g. 80). */
export function quotaStatus(task: TaskQuota, nearingPct: number): QuotaStatus {
  if (task.used <= 0) return "unused";
  const fraction = task.quota > 0 ? task.used / task.quota : INSTITUTION_OVERVIEW.EXHAUSTED_FRACTION;
  if (fraction >= INSTITUTION_OVERVIEW.EXHAUSTED_FRACTION) return "exhausted";
  if (fraction * 100 >= nearingPct) return "nearing";
  return "within";
}

/** "A", "A and B", "A, B and C". */
export function joinNames(names: readonly string[]): string {
  if (names.length <= 1) return names[0] ?? "";
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}
