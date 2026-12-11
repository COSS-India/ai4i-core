/** Usage Dashboard — Applications tab: chart buckets, row flags, API Key filters. Pure. */
import { METERING } from "../config/meteringConstants";
import { USAGE_APPLICATIONS, type ApiKeyActivityFilter } from "../config/usageApplicationsConstants";
import type {
  ApiKeyUsageItem,
  ApplicationRequests,
} from "../types/applicationUsage";
import type { MeteringCell, MeteringGraph, MeteringGraphStep, MeteringPeriodEcho } from "../types/metering";
import type { BudgetStatus } from "../types/usageBudget";

const { COPY } = USAGE_APPLICATIONS;
const IST = METERING.IST_TIME_ZONE;

export const STEP_SECONDS: Record<MeteringGraphStep, number> = {
  "1h": 3_600,
  "1d": 86_400,
  "1w": 604_800,
};

// ---------------------------------------------------------------- activity chart

export interface ActivityChartPoint {
  /** Bar start, epoch seconds. */
  ts: number;
  /** X-axis label. */
  label: string;
  /** Tooltip heading: the bar's span. */
  title: string;
  value: number;
  /** The bar covers only part of its step (period end, or still in progress). */
  partial: boolean;
}

const hourFmt = new Intl.DateTimeFormat("en-GB", { timeZone: IST, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const dayMonthFmt = new Intl.DateTimeFormat("en-GB", { timeZone: IST, day: "numeric", month: "short" });
const dayMonthYearFmt = new Intl.DateTimeFormat("en-GB", { timeZone: IST, day: "numeric", month: "short", year: "numeric" });
const weekdayFmt = new Intl.DateTimeFormat("en-GB", { timeZone: IST, weekday: "short" });

/**
 * A bar is partial when it reaches past the period's end (the API's last bar
 * when the range is not whole steps) or past now (the hour, day or week in
 * progress).
 */
export function isPartialBucket(tsSec: number, step: MeteringGraphStep, periodEndIso: string | null, nowMs: number): boolean {
  const barEndMs = (tsSec + STEP_SECONDS[step]) * 1000;
  const periodEndMs = periodEndIso ? Date.parse(periodEndIso) : Number.NaN;
  return (Number.isFinite(periodEndMs) && barEndMs > periodEndMs) || barEndMs > nowMs;
}

/** The step the API used, or the one it would use for the period's length. */
export function resolveGraphStep(graph: MeteringGraph | null | undefined, period: MeteringPeriodEcho | null): MeteringGraphStep {
  if (graph?.step) return graph.step;
  if (!period || period.from === period.to) return "1h";
  const days = (Date.parse(period.end) - Date.parse(period.start)) / 86_400_000;
  return days > 31 ? "1w" : "1d";
}

function bucketTitle(tsSec: number, step: MeteringGraphStep, periodEndIso: string | null): string {
  const start = new Date(tsSec * 1000);
  const fullEndMs = (tsSec + STEP_SECONDS[step]) * 1000;
  const periodEndMs = periodEndIso ? Date.parse(periodEndIso) : Number.NaN;
  const endMs = Number.isFinite(periodEndMs) ? Math.min(fullEndMs, periodEndMs) : fullEndMs;
  if (step === "1h") {
    return `${dayMonthYearFmt.format(start)} · ${hourFmt.format(start)}–${hourFmt.format(new Date(endMs))}`;
  }
  if (step === "1d") return `${weekdayFmt.format(start)}, ${dayMonthYearFmt.format(start)}`;
  // Weekly: the last day inside the bar (its end is exclusive).
  const lastDay = new Date(endMs - 1);
  return `${dayMonthFmt.format(start)} – ${dayMonthYearFmt.format(lastDay)}`;
}

function bucketLabel(tsSec: number, step: MeteringGraphStep): string {
  const start = new Date(tsSec * 1000);
  return step === "1h" ? hourFmt.format(start) : dayMonthFmt.format(start);
}

/**
 * Bars of one series of `application_activity` (or any count graph), labelled
 * in IST, with the partial bar flagged. Empty when the series has no points.
 */
export function buildActivityChartData(
  graph: MeteringGraph | null | undefined,
  seriesKey: string,
  period: MeteringPeriodEcho | null,
  nowMs: number = Date.now(),
): ActivityChartPoint[] {
  const series = graph?.series?.find((s) => s.key === seriesKey);
  if (!series?.points?.length) return [];
  const step = resolveGraphStep(graph, period);
  const periodEnd = period?.end ?? null;
  return series.points.map((p) => ({
    ts: p.ts,
    label: bucketLabel(p.ts, step),
    title: bucketTitle(p.ts, step, periodEnd),
    value: Math.round(p.value),
    partial: isPartialBucket(p.ts, step, periodEnd, nowMs),
  }));
}

// ---------------------------------------------------------------- rows

/** Requests in the period, every one of them failed. */
export function hasOnlyFailedRequests(r: ApplicationRequests): boolean {
  return r.requests.count > 0 && r.successful.count === 0;
}

/** The tag next to an application's name, if any. */
export function applicationTag(r: ApplicationRequests): string | null {
  if (r.createdAfterPeriod) return COPY.TAG_CREATED_AFTER;
  if (hasOnlyFailedRequests(r)) return COPY.TAG_ONLY_FAILED;
  return null;
}

// ---------------------------------------------------------------- KPI trend

export interface KpiTrend {
  /** % change against the previous period; null when there is none to show. */
  pctChange: number | null;
  /** "Prev 1,234", or null when the API sent no previous value. */
  previous: string | null;
}

const toNumber = (v: MeteringCell["value"] | undefined): number | null => {
  if (v == null) return null;
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  const n = Number(String(v).replaceAll(",", ""));
  return Number.isFinite(n) ? n : null;
};

/** "Prev" and the change of one overview KPI (total_requests, successful, fallback_requests). */
export function kpiTrend(kpis: readonly MeteringCell[] | undefined, key: string): KpiTrend {
  const cell = kpis?.find((k) => k.key === key);
  const previous = toNumber(cell?.previous);
  if (!cell || previous == null) return { pctChange: null, previous: null };
  return {
    pctChange: cell.pct_change ?? null,
    previous: COPY.PREV(previous.toLocaleString("en-IN")),
  };
}

// ---------------------------------------------------------------- API Keys

export interface ApiKeyFilters {
  search: string;
  activity: ApiKeyActivityFilter;
  status: BudgetStatus | null;
}

export function apiKeyBudgetStatus(key: ApiKeyUsageItem): BudgetStatus {
  return USAGE_APPLICATIONS.BUDGET_STATUS[key.budgetStatus] ?? "none";
}

/** The API's last 4 characters of a key as shown: "945d" → "ak_••••945d". */
export function formatMaskedKey(lastChars: string | null | undefined): string {
  const tail = lastChars?.trim();
  return tail ? `${USAGE_APPLICATIONS.MASKED_KEY_PREFIX}${tail}` : METERING.GRAPH.EMPTY_VALUE;
}

export type ApiKeyLifecycle = "current" | "revoked" | "expired";

/** Revoked (isActive false) before expired; a missing isCurrent counts as current. */
export function apiKeyLifecycle(key: { isActive: boolean; isCurrent?: boolean }): ApiKeyLifecycle {
  if (!key.isActive) return "revoked";
  return key.isCurrent === false ? "expired" : "current";
}

/**
 * API Key Performance: current keys, plus revoked or expired keys with requests
 * or spend in the period, so the rows account for the application's figures.
 */
export function performanceApiKeys(keys: readonly ApiKeyUsageItem[] | undefined): ApiKeyUsageItem[] {
  return (keys ?? []).filter(
    (k) => apiKeyLifecycle(k) === "current" || k.requests.count > 0 || k.periodSpend.amount > 0,
  );
}

export type NonCurrentKeys = { count: number; kind: Exclude<ApiKeyLifecycle, "current"> | "mixed" };

/** How many listed keys are revoked or expired, and which; null when all are current. */
export function nonCurrentKeys(keys: readonly ApiKeyUsageItem[]): NonCurrentKeys | null {
  const lifecycles = keys.map(apiKeyLifecycle).filter((l): l is Exclude<ApiKeyLifecycle, "current"> => l !== "current");
  if (lifecycles.length === 0) return null;
  const kinds = new Set(lifecycles);
  return { count: lifecycles.length, kind: kinds.size === 1 ? lifecycles[0] : "mixed" };
}

export function filterApiKeys(keys: readonly ApiKeyUsageItem[], filters: ApiKeyFilters): ApiKeyUsageItem[] {
  const term = filters.search.trim().toLowerCase();
  return keys.filter((k) => {
    if (term && !k.keyName.toLowerCase().includes(term) && !formatMaskedKey(k.maskedKey).toLowerCase().includes(term)) {
      return false;
    }
    if (filters.activity === "with" && k.requests.count === 0) return false;
    if (filters.activity === "without" && k.requests.count > 0) return false;
    return filters.status == null || apiKeyBudgetStatus(k) === filters.status;
  });
}

/** Keys without a rate (no requests, no budget) sort last whichever way. */
const rateOrLast = (has: boolean, value: number): number => (has ? value : -1);

export const API_KEY_SORT_ACCESSORS: Record<string, (k: ApiKeyUsageItem) => string | number> = {
  name: (k) => k.keyName.toLowerCase(),
  requests: (k) => k.requests.count,
  health: (k) => rateOrLast(k.requests.count > 0, k.successful.percentage),
  budget: (k) => rateOrLast(k.allocatedBudget.amount > 0, k.spendBudget.percentage),
};
