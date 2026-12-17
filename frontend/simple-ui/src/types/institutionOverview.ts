/**
 * Usage Dashboard — Institution Admin Overview tab. The shape the UI expects
 * from the (not yet built) overview API; served by a mock until then.
 */
import type { MeteringGraph, MeteringScope } from "./metering";

/** A figure for the selected period and the same-length period before it. */
export interface OverviewFigure {
  value: number;
  /** Null when there is no previous-period history. */
  previous: number | null;
}

/** How the period's requests ended, split by whether fallback was used. */
export interface ServedBreakdown {
  successfulOnPrimary: number;
  successfulAfterFallback: number;
  failedOnPrimary: number;
  failedAfterFallback: number;
}

/** One task type's monthly quota. */
export interface TaskQuota {
  taskType: string;
  /** Unit of `used` and `quota`, e.g. "tokens", "characters", "minutes". */
  unit: string;
  used: number;
  quota: number;
}

export interface InstitutionOverview {
  scope: MeteringScope;
  generatedAt: string;
  requests: {
    total: OverviewFigure;
    /** Average requests per second over the period. */
    avgRps: OverviewFigure;
    successful: OverviewFigure;
    failed: OverviewFigure;
    /** Requests that used the fallback model, each counted once. A subset of total. */
    fallback: OverviewFigure;
  };
  served: ServedBreakdown;
  /** Successful / failed series per bucket, as on /metering/overview. */
  requestVolume: MeteringGraph;
  /** Current billing month; not affected by the period filter. */
  quota: {
    tier: string;
    /** First IST day of the billing month, "YYYY-MM-DD". */
    monthStart: string;
    /** IST day the quotas reset, "YYYY-MM-DD". */
    resetsOn: string;
    tasks: TaskQuota[];
  };
}
