import {
  Alert,
  AlertDescription,
  AlertIcon,
  AlertTitle,
  Box,
  Button,
  Flex,
  Heading,
  SimpleGrid,
  Skeleton,
  Text,
  VStack,
} from "@chakra-ui/react";
import React, { useMemo } from "react";
import { METERING } from "../../config/meteringConstants";
import { USAGE_APPLICATIONS } from "../../config/usageApplicationsConstants";
import { useApplicationDrilldown } from "../../hooks/useApplicationDrilldown";
import type { ApplicationRequestPerformance } from "../../types/applicationUsage";
import type { MeteringCell, MeteringPeriod } from "../../types/metering";
import { formatPeriodTitle } from "../../utils/meteringFormatters";
import { currentApiKeys, kpiTrend } from "../../utils/usageApplicationsModel";
import { formatCount, formatPct } from "../../utils/usageBudgetFormat";
import { MeteringEmptyState } from "../metering/MeteringChartPanel";
import MeteringSectionCard, { KpiCard } from "../metering/MeteringSectionCard";
import RequestVolumeSection from "../metering/RequestVolumeSection";
import ApiKeyPerformanceTable from "./ApiKeyPerformanceTable";

const { COPY } = USAGE_APPLICATIONS;
const KPI_KEYS = METERING.KPI.KEYS;

interface ApplicationDrilldownViewProps {
  tenantId: string;
  applicationId: number;
  /** The row's name, shown while the drill-down loads. */
  applicationName: string;
  period: MeteringPeriod;
  refreshNonce: number;
  /** Breadcrumb above the title. */
  header: React.ReactNode;
}

const PerformanceKpis: React.FC<{ perf: ApplicationRequestPerformance; kpis: readonly MeteringCell[] | undefined }> = ({
  perf,
  kpis,
}) => {
  const total = kpiTrend(kpis, KPI_KEYS.TOTAL_REQUESTS);
  const successful = kpiTrend(kpis, KPI_KEYS.SUCCESSFUL);
  const fallback = kpiTrend(kpis, KPI_KEYS.FALLBACK_REQUESTS);
  const hasRequests = perf.totalRequests.count > 0;
  const keys = perf.activeApiKeys;

  return (
    <SimpleGrid columns={{ base: 1, sm: 2, xl: 4 }} spacing={4} aria-label={COPY.PERFORMANCE_TITLE}>
      <KpiCard
        label={COPY.KPI_TOTAL_REQUESTS}
        value={formatCount(perf.totalRequests.count)}
        helper={COPY.KPI_OF_INSTITUTION(formatPct(perf.totalRequests.percentage))}
        tooltip={COPY.KPI_TOTAL_REQUESTS_TIP}
        pctChange={total.pctChange}
        previous={total.previous}
      />
      <KpiCard
        label={COPY.KPI_SUCCESSFUL}
        value={formatCount(perf.successful.count)}
        valueColor="green.500"
        helper={hasRequests ? COPY.KPI_OF_TOTAL(formatPct(perf.successful.percentage)) : METERING.GRAPH.EMPTY_VALUE}
        tooltip={COPY.KPI_SUCCESSFUL_TIP}
        pctChange={successful.pctChange}
        previous={successful.previous}
      />
      <KpiCard
        label={COPY.KPI_ACTIVE_KEYS}
        value={formatCount(keys.count)}
        helper={keys.outOf > 0 ? COPY.KPI_OF_KEYS(formatPct(keys.percentage), formatCount(keys.outOf)) : COPY.KPI_NO_KEYS}
        tooltip={COPY.KPI_ACTIVE_KEYS_TIP}
      />
      <KpiCard
        label={COPY.KPI_FALLBACK}
        value={formatCount(perf.fallback.count)}
        valueColor="orange.500"
        helper={hasRequests ? COPY.KPI_FALLBACK_RATE(formatPct(perf.fallback.rate)) : METERING.GRAPH.EMPTY_VALUE}
        tooltip={COPY.KPI_FALLBACK_TIP}
        pctChange={fallback.pctChange}
        previous={fallback.previous}
        invertTrend
      />
    </SimpleGrid>
  );
};

/**
 * One application: Request Performance KPIs (with "Prev" and the change from
 * the overview narrowed to the application), Request Activity, and API Key
 * Performance. Always one institution, so tenantId is the application's own.
 */
const ApplicationDrilldownView: React.FC<ApplicationDrilldownViewProps> = ({
  tenantId,
  applicationId,
  applicationName,
  period,
  refreshNonce,
  header,
}) => {
  const view = useApplicationDrilldown({ tenantId, applicationId, period, refreshNonce });
  const { detail, overview } = view;
  const perf = detail?.requestPerformance ?? null;
  const apiKeys = useMemo(() => currentApiKeys(detail?.apiKeys), [detail?.apiKeys]);
  const name = detail?.applicationName ?? applicationName;

  if (view.detailError && !detail) {
    return (
      <VStack align="stretch" spacing={4}>
        {header}
        <Alert status="error" borderRadius="md" alignItems="flex-start">
          <AlertIcon />
          <Box flex="1">
            <AlertTitle fontSize="sm">{COPY.DETAIL_ERROR_TITLE}</AlertTitle>
            <AlertDescription fontSize="sm">{view.detailError}</AlertDescription>
          </Box>
          <Button size="sm" variant="outline" bg="surface" onClick={() => void view.refetchDetail()}>
            {COPY.RETRY}
          </Button>
        </Alert>
      </VStack>
    );
  }

  // An all-zero series has nothing to draw: let the section show its empty state.
  const volumeGraph = perf?.totalRequests.count === 0 ? null : overview?.request_volume;

  let requestActivity: React.ReactNode;
  if (overview) {
    requestActivity = (
      <RequestVolumeSection
        graph={volumeGraph}
        scope={overview.scope}
        title={COPY.REQUEST_ACTIVITY_TITLE}
        subtitle={COPY.REQUEST_ACTIVITY_SUBTITLE}
        emptyMessage={COPY.REQUEST_ACTIVITY_EMPTY}
      />
    );
  } else if (view.overviewError) {
    requestActivity = (
      <MeteringSectionCard title={COPY.REQUEST_ACTIVITY_TITLE} sectionLabel>
        <MeteringEmptyState height={240} message={view.overviewError} />
      </MeteringSectionCard>
    );
  } else {
    requestActivity = <Skeleton h="360px" borderRadius="lg" />;
  }

  return (
    <VStack align="stretch" spacing={5}>
      {header}
      <Flex justify="space-between" align="baseline" gap={3} wrap="wrap">
        <Box>
          <Heading as="h2" size="md" color="neutral.800">
            {name}
          </Heading>
          {detail?.domain ? (
            <Text fontSize="sm" color="neutral.500">
              {detail.domain}
            </Text>
          ) : null}
        </Box>
        <Text fontSize="sm" color="neutral.500">
          {formatPeriodTitle(period)}
        </Text>
      </Flex>

      <Box as="section" aria-label={COPY.PERFORMANCE_TITLE}>
        <Text fontSize="sm" fontWeight="semibold" color="neutral.600" mb={3}>
          {COPY.PERFORMANCE_TITLE}
        </Text>
        {perf ? (
          <PerformanceKpis perf={perf} kpis={overview?.kpis} />
        ) : (
          <SimpleGrid columns={{ base: 1, sm: 2, xl: 4 }} spacing={4}>
            {[0, 1, 2, 3].map((i) => (
              <Skeleton key={i} h="132px" borderRadius="lg" />
            ))}
          </SimpleGrid>
        )}
      </Box>

      {requestActivity}

      <ApiKeyPerformanceTable apiKeys={apiKeys} activeApiKeys={perf?.activeApiKeys ?? null} isLoading={view.isDetailLoading} />
    </VStack>
  );
};

export default ApplicationDrilldownView;
