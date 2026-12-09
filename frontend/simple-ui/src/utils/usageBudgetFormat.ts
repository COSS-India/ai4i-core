/** Usage Dashboard — Budget tab display formatting. Pure. */
import { METERING } from "../config/meteringConstants";
import type { SpendBucket, SpendGranularity } from "../types/usageBudget";

const DASH = "—";

const grouped = (n: number, fractionDigits = 0): string =>
  n.toLocaleString("en-IN", { minimumFractionDigits: fractionDigits, maximumFractionDigits: fractionDigits });

/**
 * Compact INR as in the design: ₹1.25Cr, ₹10.00L, ₹4,090, ₹37.89, ₹0.
 * Paise only below ₹1,000, where rounding would hide small spends.
 */
export function formatInr(n: number | null | undefined): string {
  if (n == null || !Number.isFinite(n)) return DASH;
  const a = Math.abs(n);
  const sign = n < 0 ? "-" : "";
  if (a >= 1e7) return `${sign}₹${(a / 1e7).toFixed(2)}Cr`;
  if (a >= 1e5) return `${sign}₹${(a / 1e5).toFixed(2)}L`;
  const paise = Math.round(a * 100) % 100;
  if (a >= 1000 || paise === 0) return `${sign}₹${grouped(Math.round(a))}`;
  return `${sign}₹${grouped(a, 2)}`;
}

/** Short INR for chart axis ticks: ₹0, ₹500, ₹1.5K, ₹4K, ₹2.5L, ₹1Cr. */
export function formatInrAxis(n: number): string {
  if (!Number.isFinite(n)) return DASH;
  const a = Math.abs(n);
  const sign = n < 0 ? "-" : "";
  const short = (v: number, unit: string) => `${sign}₹${Number(v.toFixed(1))}${unit}`;
  if (a >= 1e7) return short(a / 1e7, "Cr");
  if (a >= 1e5) return short(a / 1e5, "L");
  if (a >= 1e3) return short(a / 1e3, "K");
  return short(a, "");
}

/** Exact INR for hover titles: ₹10,00,000 or ₹4,089.95. */
export function formatInrFull(n: number | null | undefined): string {
  if (n == null || !Number.isFinite(n)) return DASH;
  const sign = n < 0 ? "-" : "";
  const a = Math.abs(n);
  return `${sign}₹${Number.isInteger(a) ? grouped(a) : grouped(a, 2)}`;
}

/** 59.1% · 100% · 0% (one decimal, no trailing .0). */
export function formatPct(n: number | null | undefined): string {
  if (n == null || !Number.isFinite(n)) return DASH;
  return `${n.toFixed(1).replace(/\.0$/, "")}%`;
}

/** Whole counts with Indian grouping. */
export function formatCount(n: number): string {
  return grouped(n);
}

/** "+12.3%" / "-4%" / "0%": a signed change, one decimal, no trailing .0. */
export function formatSignedPct(n: number): string {
  let sign = "";
  if (n > 0) sign = "+";
  else if (n < 0) sign = "-";
  return `${sign}${formatPct(Math.abs(n))}`;
}

// ---------------------------------------------------------------- spend buckets (IST)

const IST = METERING.IST_TIME_ZONE;
const timeFmt = new Intl.DateTimeFormat("en-IN", { timeZone: IST, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const dayMonthFmt = new Intl.DateTimeFormat("en-IN", { timeZone: IST, day: "numeric", month: "short" });
const dayMonthYearFmt = new Intl.DateTimeFormat("en-IN", { timeZone: IST, day: "numeric", month: "short", year: "numeric" });

/** The last instant inside a bucket, for its closing date (`end` is exclusive). */
const lastInstant = (bucket: Pick<SpendBucket, "end">): Date => new Date(Date.parse(bucket.end) - 1);

/** Axis tick: "14:00" (hour), "9 Dec" (day, and the first day of a week). */
export function formatBucketTick(start: string, granularity: SpendGranularity): string {
  const date = new Date(start);
  if (Number.isNaN(date.getTime())) return DASH;
  return granularity === "hour" ? timeFmt.format(date) : dayMonthFmt.format(date);
}

/** Full bucket: "9 Dec 2026, 14:00–15:00" · "9 Dec 2026" · "1 Dec – 7 Dec 2026". */
export function formatBucketRange(bucket: Pick<SpendBucket, "start" | "end">, granularity: SpendGranularity): string {
  const start = new Date(bucket.start);
  if (Number.isNaN(start.getTime()) || Number.isNaN(Date.parse(bucket.end))) return DASH;
  switch (granularity) {
    case "hour":
      return `${dayMonthYearFmt.format(start)}, ${timeFmt.format(start)}–${timeFmt.format(new Date(bucket.end))}`;
    case "day":
      return dayMonthYearFmt.format(start);
    case "week":
      return `${dayMonthFmt.format(start)} – ${dayMonthYearFmt.format(lastInstant(bucket))}`;
  }
}
