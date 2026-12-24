import { VStack } from "@chakra-ui/react";
import React, { useMemo } from "react";
import { useInferenceTypes } from "../../hooks/useInferenceTypes";
import { useInstitutionQuota } from "../../hooks/useInstitutionQuota";
import type { OverviewResponse } from "../../types/metering";
import { filterEnabledQuotaItems } from "../../utils/usageOverview";
import MonthlyQuotaCard, { QuotaAlert } from "./MonthlyQuotaCard";
import OverviewKpiPanels from "./OverviewKpiPanels";

interface InstitutionOverviewTabProps {
  /** The period's overview; undefined while it loads or after it failed (the dashboard shows that error). */
  overview: OverviewResponse | undefined;
  /** The existing Request Volume & Health card, unchanged. */
  requestVolumeSection: React.ReactNode;
  tenantId: string | null;
  refreshNonce?: number;
}

/**
 * Institution Admin's Overview tab: quota alert, request KPIs for the period,
 * Request Volume & Health, and the monthly quota (which ignores the period).
 * The quota alert and card render whether or not the period's overview loaded.
 */
const InstitutionOverviewTab: React.FC<InstitutionOverviewTabProps> = ({
  overview,
  requestVolumeSection,
  tenantId,
  refreshNonce,
}) => {
  const quotaQuery = useInstitutionQuota(tenantId, refreshNonce);
  const { taskTypeNames } = useInferenceTypes();
  // Disabled task types are hidden; an earlier Tier left with none is dropped.
  const quota = useMemo(() => {
    if (!quotaQuery.data) return undefined;
    const tiers = quotaQuery.data.tiers
      .map((tier) => ({ ...tier, items: filterEnabledQuotaItems(tier.items, taskTypeNames) }))
      .filter((tier) => tier.isCurrent || tier.items.length > 0);
    return { ...quotaQuery.data, tiers };
  }, [quotaQuery.data, taskTypeNames]);

  return (
    <VStack align="stretch" spacing={6}>
      <QuotaAlert quota={quota} />
      {overview ? (
        <>
          <OverviewKpiPanels kpis={overview.kpis} />
          {requestVolumeSection}
        </>
      ) : null}
      {/* No institution yet means the quota query is disabled, not failed: show no card. */}
      {tenantId?.trim() ? (
        <MonthlyQuotaCard quota={quota} isLoading={quotaQuery.isLoading} isError={quotaQuery.isError} />
      ) : null}
    </VStack>
  );
};

export default InstitutionOverviewTab;
