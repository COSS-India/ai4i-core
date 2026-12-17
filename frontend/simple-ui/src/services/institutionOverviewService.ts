import type { MeteringPeriod } from "../types/metering";
import type { InstitutionOverview } from "../types/institutionOverview";
import { buildInstitutionOverviewMock } from "./mocks/institutionOverviewMock";

export type {
  InstitutionOverview,
  OverviewFigure,
  ServedBreakdown,
  TaskQuota,
} from "../types/institutionOverview";

/** Simulated network latency, so loading states can be seen while the data is mocked. */
const MOCK_LATENCY_MS = 400;

/**
 * Institution Admin Overview: request KPIs, how requests were served, request
 * volume and monthly quotas for one institution.
 *
 * The API is not built yet, so this answers with sample data. When it is,
 * add its path to apiEndpoints and replace the body with the call (for example
 * `apiClient.get(apiEndpoints.usage.institutionOverview, { params: { tenant_id, ...buildPeriodParams(period) } })`),
 * then set INSTITUTION_OVERVIEW.USES_SAMPLE_DATA to false.
 */
export async function fetchInstitutionOverview(
  tenantId: string | null,
  period: MeteringPeriod,
): Promise<InstitutionOverview> {
  await new Promise((resolve) => setTimeout(resolve, MOCK_LATENCY_MS));
  return buildInstitutionOverviewMock(tenantId, period);
}
