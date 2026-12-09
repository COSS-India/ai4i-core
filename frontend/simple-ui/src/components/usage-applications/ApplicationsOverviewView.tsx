import { Alert, AlertDescription, AlertIcon, AlertTitle, Box, Button, SimpleGrid, VStack } from "@chakra-ui/react";
import React from "react";
import { USAGE_APPLICATIONS } from "../../config/usageApplicationsConstants";
import { useApplicationsOverview, useApplicationsTable } from "../../hooks/useApplicationsTab";
import type { ApplicationUsageListItem } from "../../types/applicationUsage";
import type { MeteringPeriod } from "../../types/metering";
import ApplicationActivityChart from "./ApplicationActivityChart";
import ApplicationsKpiCards from "./ApplicationsKpiCards";
import ApplicationsTable from "./ApplicationsTable";
import TopApplicationsCard from "./TopApplicationsCard";

const { COPY } = USAGE_APPLICATIONS;

interface ApplicationsOverviewViewProps {
  /** One institution, or null for all of them (Adopter Admin). */
  tenantId: string | null;
  period: MeteringPeriod;
  refreshNonce: number;
  onOpenApplication: (row: ApplicationUsageListItem) => void;
  /** Adopter Admin, All Institutions: opens an institution's view. */
  onOpenInstitution?: (row: ApplicationUsageListItem) => void;
}

const LoadError: React.FC<{ message: string; onRetry: () => void }> = ({ message, onRetry }) => (
  <Alert status="error" borderRadius="md" alignItems="flex-start">
    <AlertIcon />
    <Box flex="1">
      <AlertTitle fontSize="sm">{COPY.ERROR_TITLE}</AlertTitle>
      <AlertDescription fontSize="sm">{message}</AlertDescription>
    </Box>
    <Button size="sm" variant="outline" bg="white" onClick={onRetry}>
      {COPY.RETRY}
    </Button>
  </Alert>
);

/**
 * The Applications tab for one scope: KPIs, Applications with Requests, Top
 * Applications and the Applications table. Mount it with `key` = the scope so
 * filters and paging reset when the institution changes.
 */
const ApplicationsOverviewView: React.FC<ApplicationsOverviewViewProps> = ({
  tenantId,
  period,
  refreshNonce,
  onOpenApplication,
  onOpenInstitution,
}) => {
  const isAllInstitutions = !tenantId;
  const overview = useApplicationsOverview({ tenantId, period, refreshNonce });
  const table = useApplicationsTable({ tenantId, period, refreshNonce });

  return (
    <VStack align="stretch" spacing={5}>
      {overview.summaryError && !overview.summary ? (
        <LoadError message={overview.summaryError} onRetry={() => void overview.refetchSummary()} />
      ) : (
        <ApplicationsKpiCards
          summary={overview.summary}
          isLoading={overview.isSummaryLoading}
          isAllInstitutions={isAllInstitutions}
        />
      )}

      <SimpleGrid columns={{ base: 1, xl: 2 }} spacing={4} alignItems="stretch">
        <ApplicationActivityChart
          overview={overview.activity}
          isLoading={overview.isActivityLoading}
          error={overview.activityError}
        />
        <TopApplicationsCard
          rows={overview.topApplications}
          isLoading={overview.isTopLoading}
          error={overview.topError}
          topN={overview.topN}
          onTopNChange={overview.setTopN}
          showInstitution={isAllInstitutions}
          onOpen={onOpenApplication}
        />
      </SimpleGrid>

      {table.error && table.rows.length === 0 ? (
        <LoadError message={table.error} onRetry={() => void table.refetch()} />
      ) : (
        <ApplicationsTable
          table={table}
          isAllInstitutions={isAllInstitutions}
          unfilteredCount={overview.summary?.totalApplications}
          onOpen={onOpenApplication}
          onOpenInstitution={isAllInstitutions ? onOpenInstitution : undefined}
        />
      )}
    </VStack>
  );
};

export default ApplicationsOverviewView;
