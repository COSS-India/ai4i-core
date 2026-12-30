/** Usage Dashboard — Institution Admin's Overview tab: figures and formatting. Pure. */
import { METERING } from "../config/meteringConstants";
import type { TenantQuotaUsage } from "../services/dto/schemas/usageOverview";
import type { MeteringCell } from "../types/metering";
import type { TenantView } from "../types/tenant";
import type {
  InstitutionQuota,
  InstitutionQuotaItem,
  QuotaStatus,
  QuotaTier,
  RequestsServed,
} from "../types/usageOverview";
import { formatPercent, parseCompactTotal } from "./meteringFormatters";

const KEYS = METERING.KPI.KEYS;
const DASH = METERING.GRAPH.EMPTY_VALUE;

export function findKpi(cells: readonly MeteringCell[], key: string): MeteringCell | undefined {
  return cells.find((cell) => cell.key === key);
}

/** Tenths of a percent, rounding a half up even when stored as 0.0499…. */
const toTenths = (pct: number) => Math.round(Number((pct * 10).toPrecision(15)));

/** A value the API sent unabbreviated: _format_count sends counts below 1,000 as plain digits. */
const PLAIN_COUNT = /^\d+(\.\d+)?$/;

/**
 * A request-count KPI as an exact number: its `count`, or its value when that
 * is a plain number. Null for a compact value ("1.2K", "1.5M") with no
 * `count`: it is rounded, and calculating from it gives wrong shares and
 * splits. Null when absent.
 */
export function kpiCount(cell: MeteringCell | undefined): number | null {
  if (!cell) return null;
  if (cell.count != null) return cell.count;
  if (typeof cell.value === "number") return cell.value;
  if (typeof cell.value !== "string") return null;
  const value = cell.value.trim();
  return PLAIN_COUNT.test(value) ? Number(value) : null;
}

/** `part` as a % of `total`; null without a total, so the share reads "—". */
export function shareOf(part: number, total: number): number | null {
  return total > 0 ? (part / total) * 100 : null;
}

/** The leading percentage of a KPI helper: "95.62% success rate" → 95.62. */
function helperPercent(cell: MeteringCell | undefined): number | null {
  const match = /^\s*(\d+(?:\.\d+)?)\s*%/.exec(cell?.helper ?? "");
  return match ? Number(match[1]) : null;
}

/** `cell` as a % of `total`, only from exact counts. */
function exactShare(cell: MeteringCell | undefined, totalCount: number | null): number | null {
  const count = kpiCount(cell);
  return count == null || totalCount == null ? null : shareOf(count, totalCount);
}

/** Successful's % of total: the API's success rate (from exact counts), else worked out from exact counts. */
function successShare(cells: readonly MeteringCell[], totalCount: number | null): number | null {
  const successful = findKpi(cells, KEYS.SUCCESSFUL);
  const pct = helperPercent(successful) ?? exactShare(successful, totalCount);
  if (pct != null) return pct;
  const failed = findKpi(cells, KEYS.FAILED);
  const failedPct = helperPercent(failed) ?? exactShare(failed, totalCount);
  return failedPct == null ? null : 100 - failedPct;
}

export interface OutcomeShares {
  successful: number | null;
  failed: number | null;
  fallback: number | null;
}

/**
 * Successful, Failed and Fallback Requests as a % of Total Requests, one
 * decimal, null ("—") when not known exactly. Successful and Failed use the
 * API's rates, worked out from exact counts; Failed is 100.0% less Successful,
 * so the two add up to 100.0%. Fallback has no API rate: it needs exact counts.
 */
export function outcomeShares(cells: readonly MeteringCell[]): OutcomeShares {
  const total = findKpi(cells, KEYS.TOTAL_REQUESTS);
  const totalCount = kpiCount(total);
  // A compact total ("1.2K") is still known to be above zero.
  const hasTraffic = (totalCount ?? parseCompactTotal(total?.value ?? "") ?? 0) > 0;
  if (!hasTraffic) return { successful: null, failed: null, fallback: null };
  const success = successShare(cells, totalCount);
  const successTenths = success == null ? null : toTenths(Math.min(100, Math.max(0, success)));
  return {
    successful: successTenths == null ? null : successTenths / 10,
    failed: successTenths == null ? null : (1000 - successTenths) / 10,
    fallback: exactShare(findKpi(cells, KEYS.FALLBACK_REQUESTS), totalCount),
  };
}

/** Sub-text of the Successful and Failed cards: "95.6% success rate". Undefined when the share isn't known. */
export function outcomeRateHelpers(cells: readonly MeteringCell[]): Record<string, string | undefined> {
  const shares = outcomeShares(cells);
  const helper = (share: number | null, suffix: string) =>
    share == null ? undefined : `${formatPercent(share)} ${suffix}`;
  return {
    [KEYS.SUCCESSFUL]: helper(shares.successful, METERING.KPI.RATE_SUFFIXES.successful),
    [KEYS.FAILED]: helper(shares.failed, METERING.KPI.RATE_SUFFIXES.failed),
  };
}

/**
 * Successful and Failed split into served by the primary model and served
 * after fallback. Null when the API doesn't report the fallback outcomes, or
 * when any of the four counts isn't exact (a compact "1.2K" with no `count`).
 */
export function splitRequestsServed(cells: readonly MeteringCell[]): RequestsServed | null {
  const successful = kpiCount(findKpi(cells, KEYS.SUCCESSFUL));
  const failed = kpiCount(findKpi(cells, KEYS.FAILED));
  const fallbackSuccessful = kpiCount(findKpi(cells, KEYS.FALLBACK_SUCCESSFUL));
  const fallbackFailed = kpiCount(findKpi(cells, KEYS.FALLBACK_FAILED));
  if (successful == null || failed == null || fallbackSuccessful == null || fallbackFailed == null) {
    return null;
  }
  return {
    successful: {
      total: successful,
      primary: Math.max(0, successful - fallbackSuccessful),
      afterFallback: fallbackSuccessful,
    },
    failed: {
      total: failed,
      primary: Math.max(0, failed - fallbackFailed),
      afterFallback: fallbackFailed,
    },
  };
}

/** Average requests per second: "0", "<0.01" below 0.01, otherwise two decimals. */
export function formatAvgRps(value: MeteringCell["value"] | undefined): string {
  let n = Number.NaN;
  if (typeof value === "number") n = value;
  else if (value != null && value !== "") n = Number(value);
  if (!Number.isFinite(n)) return DASH;
  if (n === 0) return "0";
  if (n < 0.01) return "<0.01";
  return n.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

// ---------------------------------------------------------------- monthly quota

type QuotaFigures = Pick<InstitutionQuotaItem, "quota" | "used" | "remaining" | "percentageUsed" | "percentageRemaining">;

const isNum = (n: number | null | undefined): n is number => n != null && Number.isFinite(n);

/**
 * % of the quota used, uncapped: the API's percentageUsed. Worked out the same
 * way only for a task type with no quota row (not used yet): a 0 quota with
 * any use is fully used, as billing treats it.
 */
export function quotaPercentUsed(item: QuotaFigures): number {
  if (isNum(item.percentageUsed)) return item.percentageUsed;
  if (item.quota > 0) return (item.used / item.quota) * 100;
  return item.used > 0 ? 100 : 0;
}

/**
 * Exhausted as billing enforces it: used >= quota (the kafka consumer's
 * monthly_quota_used >= monthly_quota_snap). Decided from the raw figures, not
 * percentageUsed, which the API rounds to 2 dp: 99.996 of 100 arrives as 100.0
 * though requests are still served. Any use of a 0 quota is exhausted.
 */
export function quotaExhausted(item: Pick<QuotaFigures, "quota" | "used">): boolean {
  return item.quota > 0 ? item.used >= item.quota : item.used > 0;
}

export function quotaStatus(item: QuotaFigures, nearingPct: number): QuotaStatus {
  if (quotaExhausted(item)) return "exhausted";
  if (quotaPercentUsed(item) >= nearingPct) return "nearing";
  if (item.used <= 0) return "unused";
  return "within";
}

/** Units left: the API's remaining, shown as 0 when over the quota (the API's is negative). */
export function quotaRemaining(item: QuotaFigures): number {
  return Math.max(0, isNum(item.remaining) ? item.remaining : item.quota - item.used);
}

/**
 * The API's % used and % remaining, one decimal each. Over the quota they
 * read 100.0% / 0.0% (the API sends e.g. 125 / −25). Rounding each to one
 * decimal on its own can make them add up to 100.1%, so % remaining is taken
 * as 100.0% less the rounded % used, matching the API's percentageRemaining
 * (100 − percentageUsed) to one decimal. Never reads 100.0% unless exhausted
 * (quotaExhausted), even when the API's rounded percentageUsed is 100.
 */
export function formatQuotaPercents(item: QuotaFigures): { used: string; remaining: string } {
  const pctUsed = quotaPercentUsed(item);
  const pctRemaining = isNum(item.percentageRemaining) ? item.percentageRemaining : 100 - pctUsed;
  let usedTenths = 1000 - toTenths(Math.min(100, Math.max(0, pctRemaining)));
  if (!quotaExhausted(item)) usedTenths = Math.min(usedTenths, 999);
  return { used: `${(usedTenths / 10).toFixed(1)}%`, remaining: `${((1000 - usedTenths) / 10).toFixed(1)}%` };
}

/** Width of the used part of a quota bar, 0–100. */
export function quotaBarWidth(item: QuotaFigures): number {
  return Math.min(100, Math.max(0, quotaPercentUsed(item)));
}

/** Quota units with Indian grouping; fractional units (minutes) keep up to two decimals. */
export function formatQuotaAmount(n: number): string {
  return n.toLocaleString("en-IN", { maximumFractionDigits: 2 });
}

/** Highest use first, then by name, so unused task types come last. */
export function sortQuotaItems(items: readonly InstitutionQuotaItem[]): InstitutionQuotaItem[] {
  return [...items].sort(
    (a, b) => quotaPercentUsed(b) - quotaPercentUsed(a) || a.taskType.localeCompare(b.taskType),
  );
}

/** "LLM", "LLM and ASR", "LLM, ASR and NMT". */
export function joinNames(names: readonly string[]): string {
  if (names.length <= 1) return names[0] ?? "";
  return `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;
}

/**
 * The billing month in UTC, "YYYY-MM" — the month quota enforcement counts
 * against: the kafka consumer takes billing_month from the span end time in
 * UTC, and the backend's current_billing_month() is UTC too.
 */
export function currentBillingMonth(now: Date = new Date()): string {
  return `${now.getUTCFullYear()}-${String(now.getUTCMonth() + 1).padStart(2, "0")}`;
}

function parseMonth(billingMonth: string): { year: number; month: number } | null {
  const [year, month] = billingMonth.split("-").map(Number);
  if (!year || !month || month > 12) return null;
  return { year, month };
}

/** "December 2026" for "2026-12"; the input unchanged if malformed. */
export function formatBillingMonthLong(billingMonth: string): string {
  const m = parseMonth(billingMonth);
  if (!m) return billingMonth;
  return new Date(Date.UTC(m.year, m.month - 1, 1)).toLocaleDateString("en-GB", {
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });
}

function formatUtcDay(ms: number): string {
  return new Date(ms).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
}

/** When the quota resets: the 1st of the next month, "1 Jan 2027" for "2026-12". */
export function formatQuotaResetDate(billingMonth: string): string {
  const m = parseMonth(billingMonth);
  if (!m) return DASH;
  return formatUtcDay(Date.UTC(m.year, m.month, 1));
}

/** Catalogue names compare as "llm" / "language_detection" / "language-detection" alike. */
const taskKey = (name: string) => name.trim().toLowerCase().replace(/[\s_-]+/g, "");

const tierKey = (id: string | null | undefined) => id?.trim().toLowerCase() || null;

type BreakdownTier = TenantQuotaUsage["tierBreakdown"][number];

/** usage-tenant's tierId for an institution without a Tier (the backend's _tier_key). */
const UNASSIGNED_TIER = "unassigned";

/**
 * The current Tier's id. When the institution could be read, its tier_id —
 * null there means no Tier. Only when that read failed, usage-tenant's tierId
 * (the Tier of the latest usage in the period), never its "unassigned".
 */
function currentTierId(
  tenant: Pick<TenantView, "tier_id"> | null,
  usage: Pick<TenantQuotaUsage, "tierId"> | null,
): string | null {
  if (tenant) return tierKey(tenant.tier_id);
  const fromUsage = tierKey(usage?.tierId);
  return fromUsage === UNASSIGNED_TIER ? null : fromUsage;
}

/** A Tier's task types that have a quota row this month. */
function quotaRows(tier: BreakdownTier | undefined): InstitutionQuotaItem[] {
  return (tier?.taskTypes ?? []).flatMap((row) =>
    row.quota
      ? [{
          taskType: row.taskType,
          unit: row.unit,
          quota: row.quota.limit,
          used: row.quota.used,
          remaining: row.quota.remaining ?? null,
          percentageUsed: row.quota.percentageUsed ?? null,
          percentageRemaining: row.quota.percentageRemaining ?? null,
        }]
      : [],
  );
}

/**
 * The institution's monthly quotas, one entry per Tier held this billing month
 * (usage-tenant's tierBreakdown), the current Tier first. A Tier change starts
 * a fresh quota, so each Tier's use counts only against its own quota.
 *
 * The current Tier is the institution's tier_id (see currentTierId); without
 * one there is no current Tier, and earlier Tiers are still listed. It lists
 * every task type it sets a quota for (tier_limits), so unused ones show as
 * Not used yet — tierBreakdown only has the ones used this month. Its limit
 * wins over the Tier's, since enforcement counts against it.
 */
export function buildInstitutionQuota(
  tenant: Pick<TenantView, "tier_id" | "tier_name" | "tier_limits"> | null,
  usage: TenantQuotaUsage | null,
  fallbackMonth: string,
): InstitutionQuota {
  const breakdown = usage?.tierBreakdown ?? [];
  const currentId = currentTierId(tenant, usage);
  // Set only when the current Tier came from the institution, not the usage-tenant fallback.
  const assignedId = tenant ? currentId : null;
  const tiers: QuotaTier[] = [];

  if (currentId) {
    const entry = breakdown.find((tier) => tierKey(tier.tierId) === currentId);
    const usedByTask = new Map(quotaRows(entry).map((item) => [taskKey(item.taskType), item]));
    // tier_limits describe the assigned Tier, so they only apply when that is the current one.
    const limits = assignedId ? (tenant?.tier_limits?.quotas ?? []) : [];
    const items: InstitutionQuotaItem[] = limits.map((q) => {
      const key = taskKey(q.task_type);
      const used = usedByTask.get(key);
      usedByTask.delete(key);
      return used
        ? { ...used, taskType: q.task_type, unit: q.unit }
        : { taskType: q.task_type, unit: q.unit, quota: q.monthly_quota, used: 0 };
    });
    // Quota rows the Tier's limits didn't list (e.g. they couldn't be read).
    items.push(...usedByTask.values());
    tiers.push({
      tierId: currentId,
      tierName:
        (assignedId ? tenant?.tier_name?.trim() : null) || entry?.tierName?.trim() || usage?.tier?.trim() || currentId,
      isCurrent: true,
      items: sortQuotaItems(items),
    });
  }

  breakdown
    .filter((tier) => tierKey(tier.tierId) !== currentId)
    .forEach((tier) => {
      const items = quotaRows(tier);
      if (items.length === 0) return;
      const id = tierKey(tier.tierId) ?? tier.tierId;
      tiers.push({ tierId: id, tierName: tier.tierName?.trim() || id, isCurrent: false, items: sortQuotaItems(items) });
    });

  const billingMonth =
    breakdown.flatMap((tier) => tier.taskTypes).find((row) => row.quota)?.quota?.billingMonth ?? fallbackMonth;
  return { billingMonth, tiers };
}

/** Keep only enabled task types; every item while the enabled set isn't known. */
export function filterEnabledQuotaItems(
  items: readonly InstitutionQuotaItem[],
  enabledTaskTypes: readonly string[],
): InstitutionQuotaItem[] {
  if (enabledTaskTypes.length === 0) return [...items];
  const enabled = new Set(enabledTaskTypes.map(taskKey));
  return items.filter((item) => enabled.has(taskKey(item.taskType)));
}
