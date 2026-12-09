import apiClient from "./api";
import { apiEndpoints } from "./apiEndpoints";
import { USAGE_APPLICATIONS } from "../config/usageApplicationsConstants";
import { buildPeriodParams } from "../utils/meteringDateRange";
import type { MeteringPeriod } from "../types/metering";
import type {
  ApplicationUsageDetail,
  ApplicationUsageListParams,
  ApplicationUsageListResponse,
  ApplicationUsageSummary,
} from "../types/applicationUsage";

export type {
  ApplicationUsageDetail,
  ApplicationUsageListItem,
  ApplicationUsageListResponse,
  ApplicationUsageSummary,
  ApiKeyUsageItem,
} from "../types/applicationUsage";

/** `period` query params, or none — callers outside the Usage Dashboard read only lifetime figures. */
function periodParams(period?: MeteringPeriod): Record<string, string> {
  return period ? buildPeriodParams(period) : {};
}

/**
 * `tenant_id` for one institution, or "all" for every institution (Adopter
 * Admin only). The API requires it: without one it answers 422.
 */
function tenantParams(tenantId?: string | null): Record<string, string> {
  return { tenant_id: tenantId?.trim() || USAGE_APPLICATIONS.ALL_INSTITUTIONS_TENANT_ID };
}

/** GET /pay-per-use/usage-applications-summary — one institution, or all of them with no tenantId. */
export async function fetchApplicationUsageSummary(
  tenantId: string | null,
  period?: MeteringPeriod,
): Promise<ApplicationUsageSummary> {
  const response = await apiClient.get(apiEndpoints.usage.applicationsSummary, {
    params: { ...tenantParams(tenantId), ...periodParams(period) },
  });
  return response.data;
}

/** GET /pay-per-use/usage-applications — one page of the Applications table. */
export async function fetchApplicationUsageList(
  params: ApplicationUsageListParams,
): Promise<ApplicationUsageListResponse> {
  const query: Record<string, string | number> = {
    ...tenantParams(params.tenantId),
    ...periodParams(params.period),
  };
  const search = params.search?.trim();
  if (search) query.search = search;
  if (params.show && params.show !== "all") query.show = params.show;
  if (params.sortBy) query.sortBy = params.sortBy;
  if (params.sortOrder) query.sortOrder = params.sortOrder;
  if (params.limit != null) query.limit = params.limit;
  if (params.offset != null) query.offset = params.offset;
  const response = await apiClient.get(apiEndpoints.usage.applications, { params: query });
  return response.data;
}

/** GET /pay-per-use/usage-application — one application's drill-down (always one institution). */
export async function fetchApplicationUsageDetail(
  tenantId: string,
  applicationId: number,
  period?: MeteringPeriod,
): Promise<ApplicationUsageDetail> {
  const response = await apiClient.get(apiEndpoints.usage.application, {
    params: { tenant_id: tenantId, application_id: applicationId, ...periodParams(period) },
  });
  return response.data;
}
