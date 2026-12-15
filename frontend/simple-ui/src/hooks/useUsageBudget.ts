/**
 * Usage Dashboard — Budget tab data hook. One hook for all three levels
 * (platform / institution / application): it fetches the lifetime summary and
 * the lines (with spend in the period) separately, and derives everything the
 * tab shows.
 *
 * Caching rules:
 *  - Changing the period refetches only the lines (the summary is lifetime).
 *  - Refresh (refreshNonce) and period changes keep the previous figures on
 *    screen while loading; switching to another institution/application does
 *    NOT, so one entity's numbers are never shown under another's name.
 */
import { useQuery, type Query } from "@tanstack/react-query";
import { useCallback, useMemo } from "react";
import { USAGE_BUDGET } from "../config/usageBudgetConstants";
import { useNearingExhaustionPct } from "./useNearingExhaustionPct";
import { parseMeteringError } from "../services/meteringService";
import { fetchBudgetLines, fetchBudgetSummary } from "../services/usageBudgetService";
import type { MeteringPeriod } from "../types/metering";
import type { BudgetLines, BudgetScope, BudgetSummary } from "../types/usageBudget";
import { periodQueryKeyParts } from "../utils/meteringDateRange";
import { meteringQueryDefaults, meteringQueryKey } from "../utils/meteringQuery";
import {
  budgetAssignment,
  budgetScopeKey,
  budgetUtilisation,
  buildBudgetRows,
  countByStatus,
  riskCounts,
  spendStats,
  type BudgetAssignment,
  type BudgetRow,
  type BudgetStatusCounts,
  type BudgetUtilisation,
  type SpendStats,
} from "../utils/usageBudgetModel";

/** Position of the scope key in every budget query key: ["metering", <query>, <scopeKey>, ...]. */
const SCOPE_KEY_INDEX = 2;

/** Keep the previous data as a placeholder only while the scope is unchanged. */
function keepForSameScope<T>(scopeKey: string) {
  return (previous: T | undefined, previousQuery: Query<T, Error, T, readonly unknown[]> | undefined) =>
    previousQuery?.queryKey[SCOPE_KEY_INDEX] === scopeKey ? previous : undefined;
}

export interface UseUsageBudgetOptions {
  scope: BudgetScope;
  period: MeteringPeriod;
  refreshNonce?: number;
  enabled?: boolean;
}

export interface UsageBudgetView {
  summary: BudgetSummary | undefined;
  /** Overview card: the subject's own budget. */
  overview: BudgetUtilisation | null;
  /** Lines in scope, for "N of M" and "Across all N". */
  lineTotal: number;
  /** Risk cards: lines per status. */
  statusCounts: BudgetStatusCounts | null;
  /** Table rows: lifetime figures joined with spend in the period. */
  rows: BudgetRow[];
  /** Budget handed down to the lines (used for API Keys). null without a budget. */
  assignment: BudgetAssignment | null;
  /** Spending Activity figures. */
  stats: SpendStats | null;
  isSummaryLoading: boolean;
  isLinesLoading: boolean;
  /** Background refetch (Refresh / period change) with figures still on screen. */
  isFetching: boolean;
  summaryError: string | null;
  linesError: string | null;
  /** Configured Nearing Exhaustion threshold (% of budget used) the statuses were worked out with. */
  nearingPct: number;
  /** Retry both requests (after an error). */
  refetch: () => void;
}

export function useUsageBudget({
  scope,
  period,
  refreshNonce = 0,
  enabled = true,
}: UseUsageBudgetOptions): UsageBudgetView {
  const scopeKey = budgetScopeKey(scope);
  const nearingPct = useNearingExhaustionPct();

  const summaryQuery = useQuery({
    queryKey: meteringQueryKey(USAGE_BUDGET.QUERY.SUMMARY, scopeKey, refreshNonce),
    queryFn: () => fetchBudgetSummary(scope),
    staleTime: meteringQueryDefaults.staleTime,
    retry: meteringQueryDefaults.retry,
    placeholderData: keepForSameScope<BudgetSummary>(scopeKey),
    enabled,
  });

  const linesQuery = useQuery({
    queryKey: meteringQueryKey(
      USAGE_BUDGET.QUERY.LINES,
      scopeKey,
      ...periodQueryKeyParts(period),
      refreshNonce,
    ),
    queryFn: () => fetchBudgetLines(scope, period),
    staleTime: meteringQueryDefaults.staleTime,
    retry: meteringQueryDefaults.retry,
    placeholderData: keepForSameScope<BudgetLines>(scopeKey),
    enabled,
  });

  const summary = summaryQuery.data;
  const lines = linesQuery.data;

  const derived = useMemo(() => {
    const lineList = lines?.lines ?? [];
    const lineCounts = lines ? countByStatus(lineList, nearingPct) : null;
    const apiCounts = summary?.apiStatusCounts;
    return {
      overview: summary ? budgetUtilisation(summary.subject.budget, nearingPct) : null,
      lineTotal: summary?.lineTotal ?? lineList.length,
      // Exhausted, No Budget and the total from the API when it sends them
      // (they cover lines the list leaves out); otherwise all from the lines.
      statusCounts:
        apiCounts && summary.lineTotal != null && lineCounts
          ? riskCounts(apiCounts, summary.lineTotal, lineCounts)
          : lineCounts,
      rows: lines ? buildBudgetRows(lines, nearingPct) : [],
      assignment: summary && lines ? budgetAssignment(summary.subject.budget, lineList) : null,
      stats: lines ? spendStats(lines) : null,
    };
  }, [summary, lines, nearingPct]);

  const { refetch: refetchSummary } = summaryQuery;
  const { refetch: refetchLines } = linesQuery;
  const refetch = useCallback(() => {
    void refetchSummary();
    void refetchLines();
  }, [refetchSummary, refetchLines]);

  return {
    summary,
    ...derived,
    isSummaryLoading: summaryQuery.isPending && enabled,
    isLinesLoading: linesQuery.isPending && enabled,
    isFetching: summaryQuery.isFetching || linesQuery.isFetching,
    summaryError: summaryQuery.error ? parseMeteringError(summaryQuery.error) : null,
    linesError: linesQuery.error ? parseMeteringError(linesQuery.error) : null,
    nearingPct,
    refetch,
  };
}
