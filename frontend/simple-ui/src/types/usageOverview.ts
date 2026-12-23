/** Usage Dashboard — Institution Admin's Overview tab. */

/** One outcome (Successful or Failed) split by where it was served. */
export interface ServedSplit {
  total: number;
  /** Served by the primary model, without fallback. */
  primary: number;
  /** Served after falling back to another model. */
  afterFallback: number;
}

export interface RequestsServed {
  successful: ServedSplit;
  failed: ServedSplit;
}

export type QuotaStatus = "exhausted" | "nearing" | "within" | "unused";

/** One task type's quota in the current billing month. */
export interface InstitutionQuotaItem {
  /** Catalogue name, e.g. "llm". */
  taskType: string;
  unit: string;
  quota: number;
  used: number;
  /** The API's figures (usage-tenant MonthlyQuota). Absent for a task type not used yet. */
  remaining?: number | null;
  percentageUsed?: number | null;
  percentageRemaining?: number | null;
}

/** One Tier the institution held this billing month, with its quotas. */
export interface QuotaTier {
  /** Lower-cased. */
  tierId: string;
  tierName: string;
  /**
   * The Tier new requests count against. Its items are every task type it
   * sets a quota for; an earlier Tier's are only those used under it.
   */
  isCurrent: boolean;
  items: InstitutionQuotaItem[];
}

/** The institution's monthly quotas. Not affected by the dashboard's period. */
export interface InstitutionQuota {
  /** "YYYY-MM". */
  billingMonth: string;
  /** The current Tier first, then earlier Tiers held this month. Empty without any Tier. */
  tiers: QuotaTier[];
}
