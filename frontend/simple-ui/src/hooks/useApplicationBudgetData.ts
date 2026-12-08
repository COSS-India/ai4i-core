import { useQuery } from "@tanstack/react-query";
import {
  fetchApplicationUsageDetail,
  fetchSpendActivity,
} from "../services/applicationUsageService";
import { parseError } from "../utils/errorHandler";
import { USAGE_SPEND_STALE_MS } from "../utils/usageSpendHelpers";
import { retryUnlessInvalidPeriod } from "../utils/meteringQuery";
import { periodQueryKeyParts } from "../utils/meteringDateRange";
import type { MeteringPeriod } from "../types/metering";

interface UseApplicationBudgetDataArgs {
  tenantId: string;
  applicationId: number;
  period: MeteringPeriod;
  refreshNonce: number;
}

/** One application's budget, API key budgets and Spending Activity. */
export function useApplicationBudgetData({
  tenantId,
  applicationId,
  period,
  refreshNonce,
}: UseApplicationBudgetDataArgs) {
  const keyParts = [tenantId, applicationId, ...periodQueryKeyParts(period), refreshNonce];

  const detailQuery = useQuery({
    queryKey: ["usage-application", ...keyParts],
    queryFn: () => fetchApplicationUsageDetail(tenantId, applicationId, period),
    staleTime: USAGE_SPEND_STALE_MS,
    retry: retryUnlessInvalidPeriod,
  });

  const activityQuery = useQuery({
    queryKey: ["spend-activity", ...keyParts],
    queryFn: () => fetchSpendActivity(tenantId, period, applicationId),
    staleTime: USAGE_SPEND_STALE_MS,
    retry: retryUnlessInvalidPeriod,
  });

  const errMsg = (e: unknown) => (e ? parseError(e).message : null);

  return {
    detail: detailQuery.data,
    activity: activityQuery.data,
    isDetailLoading: detailQuery.isLoading,
    isActivityLoading: activityQuery.isLoading,
    detailError: errMsg(detailQuery.error),
    activityError: errMsg(activityQuery.error),
  };
}
