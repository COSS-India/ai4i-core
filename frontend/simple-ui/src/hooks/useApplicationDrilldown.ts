import { useQuery } from "@tanstack/react-query";
import { USAGE_APPLICATIONS } from "../config/usageApplicationsConstants";
import { fetchApplicationUsageDetail } from "../services/applicationUsageService";
import { fetchApplicationsOverview, parseMeteringError } from "../services/meteringService";
import type { MeteringPeriod } from "../types/metering";
import { periodQueryKeyParts } from "../utils/meteringDateRange";
import { meteringQueryDefaults } from "../utils/meteringQuery";

const { QUERY } = USAGE_APPLICATIONS;

interface DrilldownArgs {
  /** The application's institution — always sent, even by the Adopter Admin. */
  tenantId: string;
  applicationId: number;
  period: MeteringPeriod;
  refreshNonce: number;
}

const errorText = (e: unknown): string | null => (e ? parseMeteringError(e) : null);

/**
 * One application's drill-down: /usage-application (Request Performance KPIs,
 * API Key Performance) and /metering/overview narrowed to the application
 * ("Prev" and the change of the KPIs, the Request Activity chart).
 */
export function useApplicationDrilldown({ tenantId, applicationId, period, refreshNonce }: DrilldownArgs) {
  const periodKey = periodQueryKeyParts(period);

  const detailQuery = useQuery({
    queryKey: [QUERY.DETAIL, tenantId, applicationId, ...periodKey, refreshNonce],
    queryFn: () => fetchApplicationUsageDetail(tenantId, applicationId, period),
    ...meteringQueryDefaults,
  });

  const overviewQuery = useQuery({
    queryKey: [QUERY.DETAIL_OVERVIEW, tenantId, applicationId, ...periodKey, refreshNonce],
    queryFn: () => fetchApplicationsOverview(period, tenantId, { applicationId }),
    ...meteringQueryDefaults,
  });

  return {
    detail: detailQuery.data ?? null,
    isDetailLoading: detailQuery.isLoading,
    detailError: errorText(detailQuery.error),
    refetchDetail: detailQuery.refetch,
    overview: overviewQuery.data ?? null,
    isOverviewLoading: overviewQuery.isLoading,
    overviewError: errorText(overviewQuery.error),
  };
}
