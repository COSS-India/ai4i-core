import { Alert, AlertDescription, AlertIcon, Box } from "@chakra-ui/react";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { USAGE_BUDGET } from "../../config/usageBudgetConstants";
import type { MeteringPeriod } from "../../types/metering";
import type { BudgetSubject } from "../../types/usageBudget";
import { budgetScopeFor, budgetScopeKey, type BudgetRow } from "../../utils/usageBudgetModel";
import BudgetBreadcrumb, { type BudgetCrumb } from "./BudgetBreadcrumb";
import BudgetLevelView from "./BudgetLevelView";

const { COPY } = USAGE_BUDGET;

export interface BudgetTabProps {
  period: MeteringPeriod;
  /**
   * Adopter Admin: the Institution filter (empty = All Institutions).
   * Institution Admin: their own institution.
   */
  tenantId: string | null;
  /**
   * Adopter Admin only: sets the Institution filter — selecting a row opens
   * that institution's view. Omitted for an Institution Admin.
   */
  onTenantChange?: (tenantId: string) => void;
  /**
   * Institution Admin: the tab only ever shows their own institution. Without
   * a tenantId it explains why instead of falling back to All Institutions.
   */
  isInstitutionAdmin?: boolean;
  refreshNonce?: number;
}

interface Drilldown {
  tenantId: string;
  institutionName: string;
  applicationId: string;
  applicationName: string;
}

/**
 * Usage Dashboard — Budget tab.
 *
 * The Institution filter picks the level (All Institutions → institution);
 * selecting an application drills into its API Keys. The drill-down belongs
 * to one institution, so changing the filter closes it.
 */
const BudgetTab: React.FC<BudgetTabProps> = ({ isInstitutionAdmin = false, ...contentProps }) =>
  isInstitutionAdmin && !contentProps.tenantId ? (
    <Alert status="warning" borderRadius="md">
      <AlertIcon />
      <AlertDescription fontSize="sm">{COPY.NO_INSTITUTION}</AlertDescription>
    </Alert>
  ) : (
    <BudgetTabContent {...contentProps} />
  );

type BudgetTabContentProps = Omit<BudgetTabProps, "isInstitutionAdmin">;

const BudgetTabContent: React.FC<BudgetTabContentProps> = ({ period, tenantId, onTenantChange, refreshNonce = 0 }) => {
  const [drill, setDrill] = useState<Drilldown | null>(null);
  const activeDrill = drill && drill.tenantId === tenantId ? drill : null;
  const scope = budgetScopeFor(tenantId, activeDrill?.applicationId);
  const scopeKey = budgetScopeKey(scope);

  // Bring the new view's top into sight when the level changes (not on first render).
  const topRef = useRef<HTMLDivElement>(null);
  const lastScopeKey = useRef(scopeKey);
  useEffect(() => {
    if (lastScopeKey.current === scopeKey) return;
    lastScopeKey.current = scopeKey;
    const node = topRef.current;
    if (node && node.getBoundingClientRect().top < 0) node.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [scopeKey]);

  const openLine = useCallback(
    (row: BudgetRow, subject: BudgetSubject) => {
      if (row.line.kind === "institution") {
        onTenantChange?.(row.line.id);
      } else if (row.line.kind === "application" && tenantId) {
        setDrill({ tenantId, institutionName: subject.name, applicationId: row.line.id, applicationName: row.line.name });
      }
    },
    [onTenantChange, tenantId],
  );

  const closeDrill = useCallback(() => setDrill(null), []);

  let header: React.ReactNode = null;
  if (activeDrill) {
    const crumbs: BudgetCrumb[] = [
      ...(onTenantChange ? [{ label: COPY.TAB_TITLE, onClick: () => onTenantChange("") }] : []),
      { label: activeDrill.institutionName, onClick: closeDrill },
      { label: activeDrill.applicationName },
    ];
    header = <BudgetBreadcrumb crumbs={crumbs} onBack={closeDrill} />;
  }

  return (
    <Box ref={topRef} scrollMarginTop="16px">
      <BudgetLevelView
        key={scopeKey}
        scope={scope}
        period={period}
        refreshNonce={refreshNonce}
        onOpenLine={scope.level === "application" ? undefined : openLine}
        header={header}
      />
    </Box>
  );
};

export default BudgetTab;
