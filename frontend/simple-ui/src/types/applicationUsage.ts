/**
 * Usage Dashboard — Applications tab (/pay-per-use/usage-application*).
 *
 * Budget: allocated, spend and remaining are lifetime figures; `periodSpend`
 * is for the period. Requests (AI4IDS-3835/3836/3840/3841) are for the
 * selected period. Applications and API Keys are current figures, whatever
 * the period.
 */
import type { MeteringPeriod, MeteringPeriodEcho } from "./metering";

export interface MoneyPercent {
  amount: number;
  percentage: number;
}

export interface CountPercent {
  count: number;
  percentage: number;
}

/** How many had at least one request in the period, as a % of `outOf`. */
export interface ActiveCount {
  count: number;
  outOf: number;
  percentage: number;
}

/** Requests sent to a fallback service, each counted once; `rate` is % of the requests. */
export interface FallbackCount {
  count: number;
  rate: number;
}

export interface ApplicationUsageSummary {
  period: MeteringPeriodEcho;
  totalApplications: number;
  allocatedBudget: MoneyPercent;
  spendBudget: MoneyPercent;
  remainingBudget: MoneyPercent;
  /** Spend across all applications in the period; % of the institution budget. */
  periodSpend: MoneyPercent;
  /** Always "lifetime"; describes `spendBudget` / `remainingBudget`. */
  billingPeriod: string;
  /** Institutions in scope (1 for one institution), whatever the period. */
  institutionCount: number;
  /**
   * Applications with a request in the period. `outOf` leaves out
   * applications created after the period, so it can be below
   * `totalApplications`.
   */
  activeApplications: ActiveCount;
}

/** An application's requests in the period. */
export interface ApplicationRequests {
  /**
   * `percentage`: % of the institution's requests, or of every institution's
   * with tenant_id "all"; deleted applications' requests included.
   */
  requests: CountPercent;
  /** % of the application's own requests. */
  successful: CountPercent;
  failed: CountPercent;
  fallback: FallbackCount;
  /** Created after the period, so it could not have had requests in it. */
  createdAfterPeriod: boolean;
}

export interface ApplicationUsageListItem extends ApplicationRequests {
  applicationId: number;
  name: string;
  domain: string | null;
  /** The application's institution; set on every row. */
  tenantId: number | null;
  institutionName: string | null;
  allocatedBudget: MoneyPercent;
  spendBudget: MoneyPercent;
  remainingBudget: MoneyPercent;
  /** Spend in the period; % of this application's allocation. */
  periodSpend: MoneyPercent;
}

export interface ApplicationUsageListResponse {
  period: MeteringPeriodEcho;
  data: ApplicationUsageListItem[];
  /** Rows matching the search and filters (for paging). */
  total: number;
  /** Requests in scope (institution, or all of them), deleted applications' included. */
  totalRequests: number;
}

/** The API's budget status of an API Key (all-time spend against its allocation). */
export type ApiKeyBudgetStatus = "NO_BUDGET" | "WITHIN_LIMIT" | "NEARING_EXHAUSTION" | "EXHAUSTED";

export interface ApiKeyUsageItem {
  keyId: number;
  keyName: string;
  /** The key's last 4 characters; shown as ak_••••945d (formatMaskedKey). */
  maskedKey: string;
  isActive: boolean;
  /** Neither revoked nor expired. API Key Performance also lists non-current keys used in the period. */
  isCurrent: boolean;
  /** `percentage`: % of the application's requests. */
  requests: CountPercent;
  /** % of the key's own requests. */
  successful: CountPercent;
  failed: CountPercent;
  budgetStatus: ApiKeyBudgetStatus;
  allocatedBudget: MoneyPercent;
  spendBudget: MoneyPercent;
  remainingBudget: MoneyPercent;
  /** Spend in the period; % of this key's allocation. */
  periodSpend: MoneyPercent;
}

export interface ApplicationUsageTotals {
  allocatedBudget: number;
  spendBudget: number;
  remainingBudget: number;
  /** Σ keys, period. */
  periodSpend: number;
}

/** The drill-down's Request Performance KPIs. */
export interface ApplicationRequestPerformance {
  institutionRequests: number;
  /** `percentage`: % of the institution's requests. */
  totalRequests: CountPercent;
  /** % of the application's requests. */
  successful: CountPercent;
  failed: CountPercent;
  activeApiKeys: ActiveCount;
  fallback: FallbackCount;
}

export interface ApplicationUsageDetail {
  period: MeteringPeriodEcho;
  applicationId: number;
  applicationName: string;
  domain: string | null;
  allocatedBudget: MoneyPercent;
  spendBudget: MoneyPercent;
  remainingBudget: MoneyPercent;
  /** Spend in the period; % of the application's allocation. */
  periodSpend: MoneyPercent;
  apiKeys: ApiKeyUsageItem[];
  totals: ApplicationUsageTotals;
  requestPerformance?: ApplicationRequestPerformance | null;
}

/** The Applications table's Show filter. */
export type ApplicationShowFilter = "all" | "with_requests" | "without_requests" | "only_failed";

/** The list API's sort columns. */
export type ApplicationSortBy =
  | "periodSpend"
  | "name"
  | "institution"
  | "requests"
  | "successRate"
  | "fallback"
  | "fallbackRate";

export interface ApplicationUsageListParams {
  /** One institution; null or omitted for all of them (sent as tenant_id "all", Adopter Admin only). */
  tenantId?: string | null;
  /** Omitted outside the Usage Dashboard, where only the lifetime figures are read. */
  period?: MeteringPeriod;
  /** Application name contains; for all institutions, institution name too. */
  search?: string;
  show?: ApplicationShowFilter;
  sortBy?: ApplicationSortBy;
  sortOrder?: "asc" | "desc";
  limit?: number;
  offset?: number;
}
