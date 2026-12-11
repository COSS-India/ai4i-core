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
   * Adopter Admin only: sets the Institution filter. Opening an application
   * moves it to the application's institution; Back restores it. Omitted for
   * an Institution Admin.
   */
  onTenantChange?: (tenantId: string) => void;
  /** Institution Admin: never falls back to All Institutions without a tenantId. */
  isInstitutionAdmin?: boolean;
  refreshNonce?: number;
}

interface Drilldown {
  /** The Institution filter the drill-down is shown under; changing the filter closes it. */
  scope: string;
  /** The Institution filter when it opened: Back returns to it. */
  origin: string;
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
  // Under a drill-down the overview keeps the scope it was opened from, so Back finds it as it was.
  const overviewScope = activeDrill ? activeDrill.origin : scope;
  const viewKey = activeDrill ? `app:${activeDrill.tenantId}:${activeDrill.applicationId}` : `scope:${scope}`;

  // Moving the Institution filter off the drill-down closes it, so returning to that institution shows its overview.
  if (drill && drill.scope !== scope) setDrill(null);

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
      // The Adopter Admin's Institution filter follows the application to its institution.
      const followsFilter = Boolean(onTenantChange) && appTenant !== scope;
      setDrill({
        scope: followsFilter ? appTenant : scope,
        origin: scope,
        tenantId: appTenant,
        applicationId: row.applicationId,
        applicationName: row.name,
        institutionName: row.institutionName,
      });
      if (followsFilter) onTenantChange?.(appTenant);
    },
    [scope, onTenantChange],
  );

  /** Back: closes the drill-down and puts the Institution filter back where it was. */
  const closeDrill = useCallback(() => {
    if (activeDrill && activeDrill.origin !== scope) onTenantChange?.(activeDrill.origin);
    setDrill(null);
  }, [activeDrill, scope, onTenantChange]);

  /** The institution breadcrumb: that institution's overview, which the filter already shows. */
  const openInstitution = useCallback(() => setDrill(null), []);

  let drillView: React.ReactNode = null;
  if (activeDrill) {
    const crumbs: BudgetCrumb[] = [{ label: COPY.BREADCRUMB_ROOT, onClick: closeDrill }];
    // The Adopter Admin can step up to the application's institution.
    if (onTenantChange && activeDrill.institutionName) {
      crumbs.push({ label: activeDrill.institutionName, onClick: openInstitution });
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
          key={`scope:${overviewScope}`}
          tenantId={overviewScope || null}
          period={period}
          refreshNonce={refreshNonce}
          onOpenApplication={openApplication}
        />
      </Box>
    </Box>
  );
};

export default ApplicationsTab;
