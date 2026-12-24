/**
 * Usage Dashboard — Institution Admin's Overview tab: the monthly quota. Each
 * Tier's use this month comes from GET /usage-tenant's tierBreakdown; the
 * current Tier and its full quota list from the institution (GET /tenants/{id}).
 * Neither depends on the period.
 */
import { apiService } from "./api";
import { apiEndpoints } from "./apiEndpoints";
import { tenantQuotaUsageSchema, type TenantQuotaUsage } from "./dto/schemas/usageOverview";
import { getViewTenant } from "./tenantService";
import { buildInstitutionQuota, currentBillingMonth } from "../utils/usageOverview";
import type { InstitutionQuota } from "../types/usageOverview";

export type { InstitutionQuota, InstitutionQuotaItem, QuotaStatus, QuotaTier } from "../types/usageOverview";

export async function fetchInstitutionQuota(tenantId: string): Promise<InstitutionQuota> {
  const [usage, tenant] = await Promise.all([
    apiService.get(apiEndpoints.usage.tenant, {
      suppressErrorAlert: true,
      params: { tenant_id: tenantId },
      responseSchema: tenantQuotaUsageSchema,
    }),
    // Without it the quota still shows, from usage-tenant's own tierId.
    getViewTenant(tenantId).catch(() => null),
  ]);
  return buildInstitutionQuota(tenant, usage.data as TenantQuotaUsage, currentBillingMonth());
}
