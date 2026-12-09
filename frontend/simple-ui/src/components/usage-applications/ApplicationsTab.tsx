import { Alert, AlertDescription, AlertIcon, Box } from "@chakra-ui/react";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { USAGE_APPLICATIONS } from "../../config/usageApplicationsConstants";
import type { ApplicationUsageListItem } from "../../types/applicationUsage";
import type { MeteringPeriod } from "../../types/metering";
import BudgetBreadcrumb, { type BudgetCrumb } from "../usage-budget/BudgetBreadcrumb";
import ApplicationDrilldownView from "./ApplicationDrilldownView";
import ApplicationsOverviewView from "./ApplicationsOverviewView";

const { COPY } = USAGE_APPLICATIONS;

export interface ApplicationsTabProps {
  period: MeteringPeriod;
  /**
   * Adopter Admin: the Institution filter (empty = All Institutions).
   * Institution Admin: their own institution.
   */
  tenantId: string | null;
  /**
   * Adopter Admin only: sets the Institution filter — an institution's name
   * opens its view. Omitted for an Institution Admin.
   */
  onTenantChange?: (tenantId: string) => void;
  /** Institution Admin: never falls back to All Institutions without a tenantId. */
  isInstitutionAdmin?: boolean;
  refreshNonce?: number;
}

interface Drilldown {
  /** The Institution filter when it opened; changing the filter closes it. */
  scope: string;
  /** The application's institution: the drill-down always sends it. */
  tenantId: string;
  applicationId: number;
  applicationName: string;
  institutionName: string | null;
}

/**
 * Usage Dashboard — Applications tab: KPIs, Applications with Requests, Top
 * Applications and the Applications table for one institution or all of
 * them; selecting an application opens its drill-down.
 */
const ApplicationsTab: React.FC<ApplicationsTabProps> = ({ isInstitutionAdmin = false, ...contentProps }) =>
  isInstitutionAdmin && !contentProps.tenantId ? (
    <Alert status="warning" borderRadius="md">
      <AlertIcon />
      <AlertDescription fontSize="sm">{COPY.NO_INSTITUTION}</AlertDescription>
    </Alert>
  ) : (
    <ApplicationsTabContent {...contentProps} />
  );

type ApplicationsTabContentProps = Omit<ApplicationsTabProps, "isInstitutionAdmin">;

const ApplicationsTabContent: React.FC<ApplicationsTabContentProps> = ({
  period,
  tenantId,
  onTenantChange,
  refreshNonce = 0,
}) => {
  const scope = tenantId?.trim() ?? "";
  const [drill, setDrill] = useState<Drilldown | null>(null);
  const activeDrill = drill?.scope === scope ? drill : null;
  const viewKey = activeDrill ? `app:${activeDrill.tenantId}:${activeDrill.applicationId}` : `scope:${scope}`;

  // Bring the new view's top into sight when it changes (not on first render).
  const topRef = useRef<HTMLDivElement>(null);
  const lastViewKey = useRef(viewKey);
  useEffect(() => {
    if (lastViewKey.current === viewKey) return;
    lastViewKey.current = viewKey;
    const node = topRef.current;
    if (!node) return;
    if (node.getBoundingClientRect().top < 0) node.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [viewKey]);

  const openApplication = useCallback(
    (row: ApplicationUsageListItem) => {
      const appTenant = row.tenantId != null ? String(row.tenantId) : scope;
      if (!appTenant) return;
      setDrill({
        scope,
        tenantId: appTenant,
        applicationId: row.applicationId,
        applicationName: row.name,
        institutionName: row.institutionName,
      });
    },
    [scope],
  );

  const openInstitution = useCallback(
    (row: ApplicationUsageListItem) => {
      if (row.tenantId != null) onTenantChange?.(String(row.tenantId));
    },
    [onTenantChange],
  );

  const closeDrill = useCallback(() => setDrill(null), []);

  let drillView: React.ReactNode = null;
  if (activeDrill) {
    const crumbs: BudgetCrumb[] = [{ label: COPY.BREADCRUMB_ROOT, onClick: closeDrill }];
    // The Adopter Admin can step up to the application's institution.
    if (onTenantChange && activeDrill.institutionName) {
      const institutionTenant = activeDrill.tenantId;
      crumbs.push({
        label: activeDrill.institutionName,
        onClick: scope === institutionTenant ? closeDrill : () => onTenantChange(institutionTenant),
      });
    }
    crumbs.push({ label: activeDrill.applicationName });
    drillView = (
      <ApplicationDrilldownView
        key={`${activeDrill.tenantId}:${activeDrill.applicationId}`}
        tenantId={activeDrill.tenantId}
        applicationId={activeDrill.applicationId}
        applicationName={activeDrill.applicationName}
        period={period}
        refreshNonce={refreshNonce}
        header={<BudgetBreadcrumb crumbs={crumbs} onBack={closeDrill} />}
      />
    );
  }

  return (
    <Box ref={topRef} scrollMarginTop="16px">
      {drillView}
      {/* Stays mounted under a drill-down, so Back returns to the same search, filters and page. */}
      <Box display={activeDrill ? "none" : "block"}>
        <ApplicationsOverviewView
          key={`scope:${scope}`}
          tenantId={scope || null}
          period={period}
          refreshNonce={refreshNonce}
          onOpenApplication={openApplication}
          onOpenInstitution={onTenantChange ? openInstitution : undefined}
        />
      </Box>
    </Box>
  );
};

export default ApplicationsTab;
