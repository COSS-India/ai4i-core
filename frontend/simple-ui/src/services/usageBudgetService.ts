/**
 * Usage Dashboard — Budget tab API client: the one place the tab gets
 * data. Reads the existing pay-per-use usage APIs and maps them to the tab's
 * model (see types/usageBudget.ts for which endpoint serves which level).
 */
import type { z } from "zod";
import { INSTITUTION } from "../config/constants";
import { apiService } from "./api";
import { apiEndpoints } from "./apiEndpoints";
import {
  applicationUsageDetailSchema,
  applicationUsagePageSchema,
  applicationUsageSummarySchema,
  tenantBudgetResponseSchema,
  tenantUsagePageSchema,
  usageSummaryBudgetResponseSchema,
  type SpendActivityDto,
} from "./dto/schemas/usageBudget";
import { getViewTenant } from "./tenantService";
import {
  apiKeyLines,
  applicationLines,
  applicationSummary,
  institutionLines,
  institutionSummary,
  platformSummary,
} from "./usageBudgetMapping";
import { buildPeriodParams } from "../utils/meteringDateRange";
import type { MeteringPeriod, MeteringPeriodEcho } from "../types/metering";
import type { BudgetLines, BudgetScope, BudgetSummary } from "../types/usageBudget";

export type {
  BudgetLine,
  BudgetLines,
  BudgetScope,
  BudgetStatus,
  BudgetSummary,
  SpendActivity,
  SpendBucket,
  SpendGranularity,
} from "../types/usageBudget";

/** Errors are shown inline on the tab, not as toasts. */
const SILENT = { suppressErrorAlert: true as const };

/** Largest page the list endpoints accept. */
const PAGE_LIMIT = 1000;
/** Safety stop for the page walk: 20 pages of 1,000 rows. */
const MAX_PAGES = 20;

async function get<S extends z.ZodTypeAny>(url: string, params: Record<string, string | number>, schema: S): Promise<z.infer<S>> {
  const response = await apiService.get(url, { ...SILENT, params, responseSchema: schema });
  return response.data as z.infer<S>;
}

interface Page<T> {
  period: MeteringPeriodEcho;
  total: number;
  data: T[];
  spendActivity?: SpendActivityDto | null;
}

interface AllPages<T> {
  period: MeteringPeriodEcho;
  data: T[];
  spendActivity: SpendActivityDto | null;
}

/**
 * Every row of a paginated list endpoint, with the first page's period and
 * spend activity (both the same on every page).
 */
async function fetchAllPages<T>(fetchPage: (offset: number) => Promise<Page<T>>): Promise<AllPages<T>> {
  const first = await fetchPage(0);
  const data = [...first.data];
  for (let page = 1; page < MAX_PAGES && data.length < first.total; page++) {
    const next = await fetchPage(data.length);
    if (next.data.length === 0) break;
    data.push(...next.data);
  }
  if (data.length < first.total) {
    throw new Error(`Only ${data.length} of ${first.total} rows could be loaded.`);
  }
  return { period: first.period, data, spendActivity: first.spendActivity ?? null };
}

/** The institution's name for the overview; the generic word when it can't be read. */
async function institutionName(tenantId: string): Promise<string> {
  try {
    const tenant = await getViewTenant(tenantId);
    return tenant.organisation || INSTITUTION;
  } catch {
    return INSTITUTION;
  }
}

/** Overview figures for the scope. Lifetime; not affected by the period. */
export async function fetchBudgetSummary(scope: BudgetScope): Promise<BudgetSummary> {
  const ep = apiEndpoints.usage;
  switch (scope.level) {
    case "platform":
      return platformSummary(await get(ep.summary, {}, usageSummaryBudgetResponseSchema));
    case "institution": {
      // The budget is lifetime, so usage-tenant's period (its default) doesn't matter here.
      const [tenant, applications, name] = await Promise.all([
        get(ep.tenant, { tenant_id: scope.tenantId }, tenantBudgetResponseSchema),
        get(ep.applicationsSummary, { tenant_id: scope.tenantId }, applicationUsageSummarySchema),
        institutionName(scope.tenantId),
      ]);
      return institutionSummary(scope.tenantId, name, tenant, applications);
    }
    case "application":
      return applicationSummary(
        await get(
          ep.application,
          { tenant_id: scope.tenantId, application_id: scope.applicationId },
          applicationUsageDetailSchema,
        ),
      );
  }
}

/** Every line in scope with its lifetime budget, and its spend in the period. */
export async function fetchBudgetLines(scope: BudgetScope, period: MeteringPeriod): Promise<BudgetLines> {
  const ep = apiEndpoints.usage;
  const periodParams = buildPeriodParams(period);
  switch (scope.level) {
    case "platform": {
      const { period: echo, data, spendActivity } = await fetchAllPages((offset) =>
        get(ep.tenants, { ...periodParams, sortOrder: "desc", limit: PAGE_LIMIT, offset }, tenantUsagePageSchema),
      );
      return institutionLines(data, echo, spendActivity);
    }
    case "institution": {
      const { period: echo, data, spendActivity } = await fetchAllPages((offset) =>
        get(
          ep.applications,
          { tenant_id: scope.tenantId, ...periodParams, sortOrder: "desc", limit: PAGE_LIMIT, offset },
          applicationUsagePageSchema,
        ),
      );
      return applicationLines(data, echo, spendActivity);
    }
    case "application":
      return apiKeyLines(
        await get(
          ep.application,
          { tenant_id: scope.tenantId, application_id: scope.applicationId, ...periodParams },
          applicationUsageDetailSchema,
        ),
      );
  }
}
