import { useQuery } from "@tanstack/react-query";
import { INSTITUTION_OVERVIEW } from "../config/institutionOverviewConstants";
import { parseMeteringError } from "../services/meteringService";
import { fetchInstitutionOverview } from "../services/institutionOverviewService";
import type { MeteringPeriod } from "../types/metering";
import { periodQueryKeyParts } from "../utils/meteringDateRange";
import { meteringQueryDefaults, meteringQueryKey } from "../utils/meteringQuery";

interface UseInstitutionOverviewOptions {
  tenantId: string | null;
  period: MeteringPeriod;
  /** Bumped by the dashboard's Refresh. */
  refreshNonce?: number;
}

/** Institution Admin Overview tab data, keyed by institution, period and refresh. */
export function useInstitutionOverview({ tenantId, period, refreshNonce = 0 }: UseInstitutionOverviewOptions) {
  const query = useQuery({
    queryKey: meteringQueryKey(
      INSTITUTION_OVERVIEW.QUERY.OVERVIEW,
      tenantId ?? "",
      ...periodQueryKeyParts(period),
      refreshNonce,
    ),
    queryFn: () => fetchInstitutionOverview(tenantId, period),
    ...meteringQueryDefaults,
  });
  return {
    data: query.data,
    isLoading: query.isLoading,
    errorMessage: query.error ? parseMeteringError(query.error) : null,
  };
}
