import { SimpleGrid, Skeleton } from "@chakra-ui/react";
import React from "react";
import { USAGE_APPLICATIONS } from "../../config/usageApplicationsConstants";
import type { ApplicationUsageSummary } from "../../types/applicationUsage";
import { formatCount, formatPct } from "../../utils/usageBudgetFormat";
import { KpiCard } from "../metering/MeteringSectionCard";

const { COPY } = USAGE_APPLICATIONS;

interface ApplicationsKpiCardsProps {
  summary: ApplicationUsageSummary | null;
  isLoading: boolean;
  /** All Institutions: Total Applications says how many institutions it spans. */
  isAllInstitutions: boolean;
}

function activeHelper(summary: ApplicationUsageSummary): string {
  const { outOf, percentage } = summary.activeApplications;
  if (outOf === 0) return COPY.NO_APPLICATIONS_YET;
  // Applications created after the period are left out of the %.
  if (outOf < summary.totalApplications) return COPY.ACTIVE_OF_ELIGIBLE(formatPct(percentage), formatCount(outOf));
  return COPY.ACTIVE_OF_ALL(formatPct(percentage));
}

/**
 * Total Applications and Active Applications. The API Key KPIs and the
 * previous-period trends of the design have no API yet, so they are left out.
 */
const ApplicationsKpiCards: React.FC<ApplicationsKpiCardsProps> = ({ summary, isLoading, isAllInstitutions }) => {
  if (isLoading || !summary) {
    return (
      <SimpleGrid columns={{ base: 1, sm: 2 }} spacing={4}>
        <Skeleton h="132px" borderRadius="lg" />
        <Skeleton h="132px" borderRadius="lg" />
      </SimpleGrid>
    );
  }

  const totalHelper = isAllInstitutions
    ? COPY.ACROSS_INSTITUTIONS(formatCount(summary.institutionCount), summary.institutionCount === 1)
    : COPY.CURRENTLY_REGISTERED;

  return (
    <SimpleGrid columns={{ base: 1, sm: 2 }} spacing={4} aria-label={COPY.KPI_TITLE}>
      <KpiCard
        label={COPY.TOTAL_APPLICATIONS}
        value={formatCount(summary.totalApplications)}
        helper={totalHelper}
        tooltip={COPY.TOTAL_APPLICATIONS_TIP}
      />
      <KpiCard
        label={COPY.ACTIVE_APPLICATIONS}
        value={formatCount(summary.activeApplications.count)}
        helper={activeHelper(summary)}
        tooltip={COPY.ACTIVE_APPLICATIONS_TIP}
      />
    </SimpleGrid>
  );
};

export default ApplicationsKpiCards;
