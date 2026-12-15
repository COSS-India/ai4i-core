import apiClient from "./api";
import { apiEndpoints } from "./apiEndpoints";
import type { UsageSummaryResponse, UsageSummaryParams } from "../types/usageSpend";

export type { UsageSummaryResponse } from "../types/usageSpend";

export async function fetchUsageSummary(
  params?: UsageSummaryParams,
): Promise<UsageSummaryResponse> {
  const query: Record<string, string> = {};
  if (params?.billingPeriod) query.billing_period = params.billingPeriod;
  if (params?.tierId) query.tier_id = params.tierId;
  if (params?.taskTypes) query.task_types = params.taskTypes;
  const response = await apiClient.get(apiEndpoints.usage.summary, {
    params: query,
  });
  return response.data;
}
