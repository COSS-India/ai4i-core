import { Alert, AlertIcon, Skeleton, Text, VStack } from "@chakra-ui/react";
import React, { useMemo } from "react";
import { INSTITUTION_OVERVIEW } from "../../config/institutionOverviewConstants";
import { useInstitutionOverview } from "../../hooks/useInstitutionOverview";
import { useNearingExhaustionPct } from "../../hooks/useNearingExhaustionPct";
import type { MeteringPeriod } from "../../types/metering";
import { shareOf } from "../../utils/institutionOverviewModel";
import { formatMeteringDateRange } from "../../utils/meteringDateRange";
import { formatCount, formatPct } from "../../utils/usageBudgetFormat";
import { MeteringAlerts } from "../metering/MeteringAsyncState";
import RequestVolumeSection from "../metering/RequestVolumeSection";
import { NUM } from "../usage-budget/BudgetPrimitives";
import MonthlyQuotaCard, { QuotaAlertBanner, rankQuotas } from "./MonthlyQuotaCard";
import RequestKpiBand from "./RequestKpiBand";

const { COPY, COLORS } = INSTITUTION_OVERVIEW;

interface InstitutionOverviewTabProps {
  period: MeteringPeriod;
  tenantId: string | null;
  refreshNonce?: number;
}

/** "1,234 requests · 96.2% successful · 3.8% failed" for the volume card header. */
const VolumeSummary: React.FC<{ total: number; successful: number; failed: number }> = ({ total, successful, failed }) =>
  total === 0 ? (
    <Text fontSize="sm" color="gray.500">
      {COPY.NO_REQUESTS}
    </Text>
  ) : (
    <Text fontSize="sm" color="gray.600" sx={NUM}>
      <Text as="b" fontSize="md" color="gray.800">
        {formatCount(total)}
      </Text>{" "}
      {COPY.VOLUME_SUMMARY_NOUN(total)} ·{" "}
      <Text as="span" color={COLORS.SUCCESS_TEXT}>
        {COPY.PCT_SUCCESSFUL(formatPct(shareOf(successful, total)))}
      </Text>{" "}
      ·{" "}
      <Text as="span" color={COLORS.FAILED_TEXT}>
        {COPY.PCT_FAILED(formatPct(shareOf(failed, total)))}
      </Text>
    </Text>
  );

/**
 * Institution Admin Overview: quota alert, request KPIs (with how requests
 * were served), request volume and monthly quota utilisation.
 */
const InstitutionOverviewTab: React.FC<InstitutionOverviewTabProps> = ({ period, tenantId, refreshNonce }) => {
  const { data, isLoading, errorMessage } = useInstitutionOverview({ tenantId, period, refreshNonce });
  const nearingPct = useNearingExhaustionPct();
  const quotas = useMemo(() => (data ? rankQuotas(data.quota.tasks, nearingPct) : []), [data, nearingPct]);

  if (errorMessage && !data) return <MeteringAlerts errorMessage={errorMessage} />;

  if (isLoading || !data) {
    return (
      <VStack align="stretch" spacing={4}>
        <Skeleton h="210px" borderRadius="xl" />
        <Skeleton h="320px" borderRadius="lg" />
        <Skeleton h="220px" borderRadius="lg" />
      </VStack>
    );
  }

  const { total, successful, failed } = data.requests;
  const step = data.requestVolume.step ?? "1d";

  return (
    <VStack align="stretch" spacing={4}>
      {INSTITUTION_OVERVIEW.USES_SAMPLE_DATA ? (
        <Alert status="info" variant="subtle" borderRadius="md" fontSize="sm" py={2}>
          <AlertIcon boxSize={4} />
          {COPY.SAMPLE_DATA_NOTE}
        </Alert>
      ) : null}
      <QuotaAlertBanner quotas={quotas} resetsOn={data.quota.resetsOn} />
      <RequestKpiBand data={data} />
      <RequestVolumeSection
        graph={data.requestVolume}
        scope={data.scope}
        subtitle={COPY.VOLUME_SUBTITLE(COPY.GRANULARITY[step], formatMeteringDateRange(data.scope.period))}
        action={<VolumeSummary total={total.value} successful={successful.value} failed={failed.value} />}
      />
      <MonthlyQuotaCard quota={data.quota} quotas={quotas} />
    </VStack>
  );
};

export default InstitutionOverviewTab;
