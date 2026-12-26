import { Alert, AlertDescription, AlertIcon, AlertTitle, Box, Button, VStack } from "@chakra-ui/react";
import React, { useCallback, useRef, useState } from "react";
import { USAGE_BUDGET } from "../../config/usageBudgetConstants";
import { useUsageBudget } from "../../hooks/useUsageBudget";
import type { MeteringPeriod } from "../../types/metering";
import type { BudgetScope, BudgetStatus, BudgetSubject } from "../../types/usageBudget";
import type { BudgetRow } from "../../utils/usageBudgetModel";
import BudgetLinesTable from "./BudgetLinesTable";
import BudgetOverviewCard from "./BudgetOverviewCard";
import BudgetRiskCard from "./BudgetRiskCard";
import SpendingActivityCard from "./SpendingActivityCard";

const { COPY, LEVEL_COPY } = USAGE_BUDGET;

interface BudgetLevelViewProps {
  scope: BudgetScope;
  period: MeteringPeriod;
  refreshNonce: number;
  /** Opens a line's own budget view; omitted where lines have none (API Keys). */
  onOpenLine?: (row: BudgetRow, subject: BudgetSubject) => void;
  /** Shown above the sections (breadcrumb). */
  header?: React.ReactNode;
}

/**
 * One level of the Budget tab — the same four sections at every level:
 * overview, risk, spending activity, utilisation table. Mount it with
 * `key={scopeKey}` so filters reset when the scope changes.
 */
const BudgetLevelView: React.FC<BudgetLevelViewProps> = ({ scope, period, refreshNonce, onOpenLine, header }) => {
  const view = useUsageBudget({ scope, period, refreshNonce });
  const copy = LEVEL_COPY[scope.level];

  const [statusFilter, setStatusFilter] = useState<BudgetStatus | null>(null);
  const [tableResetKey, setTableResetKey] = useState(0);
  const tableRef = useRef<HTMLDivElement>(null);

  /** Risk card: filter the table to a status (again to clear) and bring it into view. */
  const selectStatus = useCallback((status: BudgetStatus) => {
    setStatusFilter((current) => (current === status ? null : status));
    setTableResetKey((k) => k + 1);
    requestAnimationFrame(() => tableRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }));
  }, []);

  const subject = view.summary?.subject;
  const handleOpen = onOpenLine && subject ? (row: BudgetRow) => onOpenLine(row, subject) : undefined;
  const isLoading = view.isSummaryLoading || view.isLinesLoading;
  const blockingError =
    (view.summaryError && !view.summary ? view.summaryError : null) ??
    (view.linesError && view.rows.length === 0 && !view.stats ? view.linesError : null);

  if (blockingError) {
    return (
      <VStack align="stretch" spacing={4}>
        {header}
        <Alert status="error" borderRadius="md" alignItems="flex-start">
          <AlertIcon />
          <Box flex="1">
            <AlertTitle fontSize="sm">{COPY.ERROR_TITLE}</AlertTitle>
            <AlertDescription fontSize="sm">{blockingError}</AlertDescription>
          </Box>
          <Button size="sm" variant="outline" bg="surface" onClick={view.refetch}>
            {COPY.RETRY}
          </Button>
        </Alert>
      </VStack>
    );
  }

  return (
    <VStack align="stretch" spacing={4}>
      {header}
      <BudgetOverviewCard
        level={scope.level}
        subject={subject}
        utilisation={view.overview}
        lineCount={view.lineTotal}
        isLoading={view.isSummaryLoading}
      />
      <BudgetRiskCard
        copy={copy}
        counts={view.statusCounts}
        total={view.lineTotal}
        activeStatus={statusFilter}
        onSelect={selectStatus}
        nearingPct={view.nearingPct}
        isLoading={isLoading}
      />
      <SpendingActivityCard stats={view.stats} isLoading={view.isLinesLoading} copy={copy} />
      <BudgetLinesTable
        ref={tableRef}
        level={scope.level}
        copy={copy}
        rows={view.rows}
        isLoading={view.isLinesLoading}
        statusFilter={statusFilter}
        onStatusFilterChange={setStatusFilter}
        resetKey={tableResetKey}
        onOpen={handleOpen}
        assignment={scope.level === "application" ? view.assignment : null}
      />
    </VStack>
  );
};

export default BudgetLevelView;
