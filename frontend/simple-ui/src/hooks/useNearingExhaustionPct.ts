import { useQuery } from "@tanstack/react-query";
import { METERING } from "../config/meteringConstants";
import { getNearingExhaustionPct } from "../services/configManagementService";
import { DEFAULT_NEARING_EXHAUSTION_PCT } from "../utils/usageSpendHelpers";

export const NEARING_EXHAUSTION_PCT_QUERY_KEY = ["configs", "budget-status"] as const;

/**
 * Nearing Exhaustion threshold (% of budget used) from the `budget-status` config.
 * Goes stale with the dashboard's own data; the dashboard Refresh refetches it.
 */
export function useNearingExhaustionPct(): number {
  const { data } = useQuery({
    queryKey: NEARING_EXHAUSTION_PCT_QUERY_KEY,
    queryFn: getNearingExhaustionPct,
    staleTime: METERING.QUERY.STALE_TIME_MS,
  });
  return data ?? DEFAULT_NEARING_EXHAUSTION_PCT;
}
