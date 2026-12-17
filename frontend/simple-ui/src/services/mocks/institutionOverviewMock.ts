/**
 * Sample data for the Institution Admin Overview tab until its API exists.
 *
 * Deterministic: the same day always gives the same counts, so switching
 * periods back and forth shows stable figures, and totals, outcomes, the
 * chart and the previous-period trends all add up.
 */
import { METERING } from "../../config/meteringConstants";
import type { MeteringDayKey, MeteringGraphPoint, MeteringGraphStep, MeteringPeriod } from "../../types/metering";
import type { InstitutionOverview, OverviewFigure, ServedBreakdown, TaskQuota } from "../../types/institutionOverview";
import { istDayKey } from "../../utils/meteringDateRange";

const DAY_MS = 86_400_000;
const HOUR_MS = 3_600_000;
const IST_OFFSET_MS = 330 * 60_000;
/** Beyond this many days the chart switches to weekly buckets, as the API does. */
const MAX_DAILY_BUCKETS = 31;

/**
 * FNV-1a hash of a string, scaled to [0, 1). The final mix (MurmurHash3's
 * fmix32) matters: without it, seeds differing only in the last character
 * (adjacent days) hash to nearly the same value.
 */
function noise(seed: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < seed.length; i += 1) {
    h ^= seed.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  h ^= h >>> 16;
  h = Math.imul(h, 0x85ebca6b);
  h ^= h >>> 13;
  h = Math.imul(h, 0xc2b2ae35);
  h ^= h >>> 16;
  return (h >>> 0) / 0x1_0000_0000;
}

const dayStartMs = (day: MeteringDayKey): number => Date.parse(`${day}T00:00:00.000Z`) - IST_OFFSET_MS;
const shiftDay = (day: MeteringDayKey, delta: number): MeteringDayKey =>
  new Date(Date.parse(`${day}T00:00:00.000Z`) + delta * DAY_MS).toISOString().slice(0, 10);
const daysBetween = (from: MeteringDayKey, to: MeteringDayKey): number =>
  Math.round((Date.parse(`${to}T00:00:00.000Z`) - Date.parse(`${from}T00:00:00.000Z`)) / DAY_MS) + 1;

/** Share of a day's traffic in each IST hour: quiet nights, busy afternoons. */
const HOUR_WEIGHTS = (() => {
  const raw = Array.from({ length: 24 }, (_, h) => 0.12 + Math.exp(-((h - 14) ** 2) / 20));
  const sum = raw.reduce((a, b) => a + b, 0);
  return raw.map((w) => w / sum);
})();

interface Counts {
  successful: number;
  failed: number;
  fallbackOk: number;
  fallbackFailed: number;
}

const ZERO: Counts = { successful: 0, failed: 0, fallbackOk: 0, fallbackFailed: 0 };
const add = (a: Counts, b: Counts): Counts => ({
  successful: a.successful + b.successful,
  failed: a.failed + b.failed,
  fallbackOk: a.fallbackOk + b.fallbackOk,
  fallbackFailed: a.fallbackFailed + b.fallbackFailed,
});

function dayVolume(day: MeteringDayKey): number {
  const weekday = new Date(`${day}T00:00:00.000Z`).getUTCDay();
  const weekend = weekday === 0 || weekday === 6 ? 0.55 : 1;
  return Math.round((900 + 700 * noise(`vol:${day}`)) * weekend);
}

/** One IST hour; `fraction` < 1 for the hour still in progress. */
function hourCounts(day: MeteringDayKey, hour: number, fraction = 1): Counts {
  const n = Math.round(dayVolume(day) * HOUR_WEIGHTS[hour] * fraction);
  const failed = Math.round(n * (0.015 + 0.05 * noise(`fail:${day}:${hour}`)));
  const fallback = Math.round(n * (0.03 + 0.04 * noise(`fb:${day}:${hour}`)));
  const fallbackFailed = Math.min(failed, Math.round(fallback * 0.2));
  return { successful: n - failed, failed, fallbackOk: fallback - fallbackFailed, fallbackFailed };
}

/** Hours of `day` that have data: all 24, or up to now for today. */
function hoursOf(day: MeteringDayKey, nowMs: number): { hour: number; fraction: number }[] {
  const elapsed = nowMs - dayStartMs(day);
  if (elapsed >= DAY_MS) return HOUR_WEIGHTS.map((_, hour) => ({ hour, fraction: 1 }));
  if (elapsed <= 0) return [];
  const current = Math.floor(elapsed / HOUR_MS);
  return Array.from({ length: current + 1 }, (_, hour) => ({
    hour,
    fraction: hour < current ? 1 : (elapsed - current * HOUR_MS) / HOUR_MS,
  }));
}

const dayCounts = (day: MeteringDayKey, nowMs: number): Counts =>
  hoursOf(day, nowMs).reduce((acc, { hour, fraction }) => add(acc, hourCounts(day, hour, fraction)), ZERO);

interface Span {
  from: MeteringDayKey;
  to: MeteringDayKey;
  /** For a window ending today: the instant data stops (now, or now − 1 day for its comparison). */
  cutoffMs: number;
}

function sumWindow(w: Span): Counts {
  let total = ZERO;
  for (let i = 0; i < daysBetween(w.from, w.to); i += 1) total = add(total, dayCounts(shiftDay(w.from, i), w.cutoffMs));
  return total;
}

function windowSeconds(w: Span): number {
  const end = Math.min(dayStartMs(w.to) + DAY_MS, w.cutoffMs);
  return Math.max(1, (end - dayStartMs(w.from)) / 1000);
}

function resolveWindows(period: MeteringPeriod, nowMs: number): { current: Span; previous: Span } {
  const today = istDayKey(nowMs);
  let from: MeteringDayKey;
  let to: MeteringDayKey;
  switch (period.key) {
    case "today":
      from = to = today;
      break;
    case "yesterday":
      from = to = shiftDay(today, -1);
      break;
    case "last_7_days":
      from = shiftDay(today, -6);
      to = today;
      break;
    case "custom":
      ({ from, to } = period.range);
      break;
  }
  const len = daysBetween(from, to);
  // A window that ends today is compared with the same elapsed time a period earlier.
  return {
    current: { from, to, cutoffMs: nowMs },
    previous: { from: shiftDay(from, -len), to: shiftDay(from, -1), cutoffMs: nowMs - len * DAY_MS },
  };
}

function buildSeries(w: Span): { step: MeteringGraphStep; successful: MeteringGraphPoint[]; failed: MeteringGraphPoint[] } {
  const successful: MeteringGraphPoint[] = [];
  const failed: MeteringGraphPoint[] = [];
  const push = (ms: number, c: Counts) => {
    successful.push({ ts: ms / 1000, value: c.successful });
    failed.push({ ts: ms / 1000, value: c.failed });
  };
  const len = daysBetween(w.from, w.to);
  if (len === 1) {
    for (const { hour, fraction } of hoursOf(w.from, w.cutoffMs)) {
      push(dayStartMs(w.from) + hour * HOUR_MS, hourCounts(w.from, hour, fraction));
    }
    return { step: "1h", successful, failed };
  }
  const bucketDays = len > MAX_DAILY_BUCKETS ? 7 : 1;
  for (let i = 0; i < len; i += bucketDays) {
    const start = shiftDay(w.from, i);
    const end = shiftDay(w.from, Math.min(i + bucketDays, len) - 1);
    push(dayStartMs(start), sumWindow({ from: start, to: end, cutoffMs: w.cutoffMs }));
  }
  return { step: bucketDays === 7 ? "1w" : "1d", successful, failed };
}

/**
 * Quotas for the billing month, at fixed use so every tile state shows on any
 * day: nearing (LLM, NMT), exhausted (ASR), unused (TTS) and within limit.
 */
const MONTHLY_QUOTAS: readonly TaskQuota[] = [
  { taskType: "LLM", unit: "tokens", quota: 100_000, used: 86_500 },
  { taskType: "NMT", unit: "characters", quota: 50_000, used: 41_200 },
  { taskType: "ASR", unit: "minutes", quota: 600, used: 600 },
  { taskType: "TTS", unit: "characters", quota: 200_000, used: 0 },
  { taskType: "OCR", unit: "pages", quota: 5_000, used: 3_900 },
  { taskType: "Transliteration", unit: "characters", quota: 100_000, used: 22_000 },
];

const figure = (value: number, previous: number): OverviewFigure => ({ value, previous });

export function buildInstitutionOverviewMock(
  tenantId: string | null,
  period: MeteringPeriod,
  nowMs = Date.now(),
): InstitutionOverview {
  const { current, previous } = resolveWindows(period, nowMs);
  const cur = sumWindow(current);
  const prv = sumWindow(previous);
  const total = (c: Counts) => c.successful + c.failed;
  const fallback = (c: Counts) => c.fallbackOk + c.fallbackFailed;
  const rps = (c: Counts, w: Span) => total(c) / windowSeconds(w);
  const series = buildSeries(current);

  const served: ServedBreakdown = {
    successfulOnPrimary: cur.successful - cur.fallbackOk,
    successfulAfterFallback: cur.fallbackOk,
    failedOnPrimary: cur.failed - cur.fallbackFailed,
    failedAfterFallback: cur.fallbackFailed,
  };

  const today = istDayKey(nowMs);
  const monthStart = `${today.slice(0, 8)}01`;
  const [y, m] = today.split("-").map(Number);
  const resetsOn = new Date(Date.UTC(y, m, 1)).toISOString().slice(0, 10);

  return {
    scope: {
      role: "TENANT ADMIN",
      tenant_id: tenantId,
      organisation: null,
      period: {
        key: period.key,
        from: current.from,
        to: current.to,
        start: new Date(dayStartMs(current.from)).toISOString(),
        end: new Date(dayStartMs(current.to) + DAY_MS).toISOString(),
        timezone: METERING.IST_TIME_ZONE,
      },
    },
    generatedAt: new Date(nowMs).toISOString(),
    requests: {
      total: figure(total(cur), total(prv)),
      avgRps: figure(rps(cur, current), rps(prv, previous)),
      successful: figure(cur.successful, prv.successful),
      failed: figure(cur.failed, prv.failed),
      fallback: figure(fallback(cur), fallback(prv)),
    },
    served,
    requestVolume: {
      step: series.step,
      series: [
        { key: METERING.GRAPH.SERIES_KEYS.SUCCESSFUL, label: "Successful", points: series.successful },
        { key: METERING.GRAPH.SERIES_KEYS.FAILED, label: "Failed", points: series.failed },
      ],
    },
    quota: {
      tier: "Master Tier",
      monthStart,
      resetsOn,
      tasks: MONTHLY_QUOTAS.map((task) => ({ ...task })),
    },
  };
}
