import { useQuery } from "@tanstack/react-query";
import { METERING } from "../config/meteringConstants";
import { fetchInstitutionQuota } from "../services/usageOverviewService";

/** The institution's monthly quota; not keyed by the period, which doesn't affect it. */
export function useInstitutionQuota(tenantId: string | null | undefined, refreshNonce = 0) {
  const id = tenantId?.trim() ?? "";
  return useQuery({
    queryKey: ["usage-overview", "monthly-quota", id, refreshNonce],
    queryFn: () => fetchInstitutionQuota(id),
    enabled: Boolean(id),
    staleTime: METERING.QUERY.STALE_TIME_MS,
    retry: 1,
  });
}
