import { Box, Heading, Text, VStack } from "@chakra-ui/react";
import React from "react";
import { METERING } from "../../config/meteringConstants";
import type { useMeteringDashboard } from "../../hooks/useMeteringDashboard";
import { OverviewKpiCards, ConsumptionOverviewSection } from "./OverviewSections";
import ModelConsumptionTab from "./ModelConsumptionTab";
import ApplicationsTab from "../usage-applications/ApplicationsTab";
import BudgetTab from "../usage-budget/BudgetTab";
import InstitutionOverviewTab from "../usage-overview/InstitutionOverviewTab";

type MeteringDashboardState = ReturnType<typeof useMeteringDashboard>;

interface TenantHeaderProps {
  organisationLabel: string | null;
}

export const TenantDashboardHeader: React.FC<TenantHeaderProps> = ({
  organisationLabel,
}) => (
  <>
    {organisationLabel ? (
      <Heading size="md" color="gray.700">
        {METERING.TENANT_VIEW.TITLE} · {organisationLabel}
      </Heading>
    ) : (
      <Text color="gray.600" fontSize="sm">
        {METERING.TENANT_VIEW.TITLE}
      </Text>
    )}
  </>
);

interface TenantPanelsProps {
  subTab: MeteringDashboardState["subTab"];
  period: MeteringDashboardState["period"];
  overview: MeteringDashboardState["overview"];
  requestVolumeSection: React.ReactNode;
  modelQuery: MeteringDashboardState["modelQuery"];
  parseQueryError: MeteringDashboardState["parseQueryError"];
  tenantId?: string | null;
  refreshNonce?: number;
}

export const TenantDashboardPanels: React.FC<TenantPanelsProps> = ({
  subTab,
  period,
  overview,
  requestVolumeSection,
  modelQuery,
  parseQueryError,
  tenantId,
  refreshNonce,
}) => (
  <Box pt={2}>
    {/* Not gated on the overview: the monthly quota doesn't depend on the period. */}
    {subTab === METERING.SUB_TAB.OVERVIEW ? (
      <InstitutionOverviewTab
        overview={overview}
        requestVolumeSection={requestVolumeSection}
        tenantId={tenantId ?? null}
        refreshNonce={refreshNonce}
      />
    ) : null}
    {subTab === METERING.SUB_TAB.MODEL && (
      <ModelConsumptionTab
        data={modelQuery.data}
        isLoading={modelQuery.isLoading}
        errorMessage={parseQueryError(modelQuery.error)}
        isPlatformWide={false}
      />
    )}
    {subTab === METERING.SUB_TAB.USAGE_SPEND && (
      <BudgetTab period={period} tenantId={tenantId ?? null} isInstitutionAdmin refreshNonce={refreshNonce} />
    )}
    {subTab === METERING.SUB_TAB.APPLICATIONS && (
      <ApplicationsTab period={period} tenantId={tenantId ?? null} isInstitutionAdmin refreshNonce={refreshNonce} />
    )}
  </Box>
);

interface AdopterPanelsProps {
  subTab: MeteringDashboardState["subTab"];
  period: MeteringDashboardState["period"];
  overview: MeteringDashboardState["overview"];
  tenantOrganisationById: MeteringDashboardState["tenantOrganisationById"];
  requestVolumeSection: React.ReactNode;
  topN: MeteringDashboardState["topN"];
  onTopNChange: MeteringDashboardState["setTopN"];
  modelQuery: MeteringDashboardState["modelQuery"];
  parseQueryError: MeteringDashboardState["parseQueryError"];
  scopeTenantId?: string | null;
  /** Sets the Institution filter (the Budget tab opens an institution this way). */
  onScopeTenantChange?: (tenantId: string) => void;
  refreshNonce?: number;
}

export const AdopterDashboardPanels: React.FC<AdopterPanelsProps> = ({
  subTab,
  period,
  overview,
  tenantOrganisationById,
  requestVolumeSection,
  topN,
  onTopNChange,
  modelQuery,
  parseQueryError,
  scopeTenantId,
  onScopeTenantChange,
  refreshNonce,
}) => (
  <Box pt={2}>
    {subTab === METERING.SUB_TAB.OVERVIEW && overview ? (
      <VStack align="stretch" spacing={6}>
        <OverviewKpiCards data={overview} isPlatformWide={!scopeTenantId} />
        <ConsumptionOverviewSection
          data={overview}
          tenantOrganisationById={tenantOrganisationById}
          topN={topN}
          onTopNChange={onTopNChange}
          isScopedTenant={Boolean(scopeTenantId)}
        />
        {requestVolumeSection}
      </VStack>
    ) : null}
    {subTab === METERING.SUB_TAB.MODEL && (
      <ModelConsumptionTab
        data={modelQuery.data}
        isLoading={modelQuery.isLoading}
        errorMessage={parseQueryError(modelQuery.error)}
        isPlatformWide={!scopeTenantId}
        showModelCountKpis={false}
      />
    )}
    {subTab === METERING.SUB_TAB.USAGE_SPEND && (
      <BudgetTab
        period={period}
        tenantId={scopeTenantId ?? null}
        onTenantChange={onScopeTenantChange}
        refreshNonce={refreshNonce}
      />
    )}
    {subTab === METERING.SUB_TAB.APPLICATIONS && (
      <ApplicationsTab
        period={period}
        tenantId={scopeTenantId ?? null}
        onTenantChange={onScopeTenantChange}
        refreshNonce={refreshNonce}
      />
    )}
  </Box>
);
