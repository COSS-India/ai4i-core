import { useQuery } from "@tanstack/react-query";
import { useCallback, useState } from "react";
import { USAGE_APPLICATIONS } from "../config/usageApplicationsConstants";
import {
  fetchApplicationUsageList,
  fetchApplicationUsageSummary,
} from "../services/applicationUsageService";
import { fetchApplicationsOverview, parseMeteringError } from "../services/meteringService";
import type { ApplicationShowFilter, ApplicationSortBy } from "../types/applicationUsage";
import type { MeteringPeriod } from "../types/metering";
import type { DataTableSortState } from "../utils/tableSort";
import { periodQueryKeyParts } from "../utils/meteringDateRange";
import { meteringQueryDefaults } from "../utils/meteringQuery";

const { QUERY, TABLE, DEFAULT_TOP_N } = USAGE_APPLICATIONS;

type TopN = (typeof USAGE_APPLICATIONS.TOP_N_OPTIONS)[number];

interface ScopeArgs {
  /** One institution, or null for all of them (Adopter Admin). */
  tenantId: string | null;
  period: MeteringPeriod;
  refreshNonce: number;
}

const errorText = (e: unknown): string | null => (e ? parseMeteringError(e) : null);

/**
 * The Applications tab's KPIs, Applications with Requests chart and Top
 * Applications: the same period and tenant_id on every call, so they agree
 * with each other and with the table.
 */
export function useApplicationsOverview({ tenantId, period, refreshNonce }: ScopeArgs) {
  const scope = tenantId?.trim() || null;
  const periodKey = periodQueryKeyParts(period);
  const [topN, setTopN] = useState<TopN>(DEFAULT_TOP_N);

  const summaryQuery = useQuery({
    queryKey: [QUERY.SUMMARY, scope, ...periodKey, refreshNonce],
    queryFn: () => fetchApplicationUsageSummary(scope, period),
    ...meteringQueryDefaults,
  });

  const activityQuery = useQuery({
    queryKey: [QUERY.ACTIVITY, scope, ...periodKey, refreshNonce],
    queryFn: () => fetchApplicationsOverview(period, scope, { applicationActivity: true }),
    ...meteringQueryDefaults,
  });

  // Applications without requests have nothing to rank.
  const topQuery = useQuery({
    queryKey: [QUERY.TOP, scope, ...periodKey, topN, refreshNonce],
    queryFn: () =>
      fetchApplicationUsageList({
        tenantId: scope,
        period,
        show: "with_requests",
        sortBy: "requests",
        sortOrder: "desc",
        limit: topN,
        offset: 0,
      }),
    ...meteringQueryDefaults,
  });

  return {
    summary: summaryQuery.data ?? null,
    isSummaryLoading: summaryQuery.isLoading,
    summaryError: errorText(summaryQuery.error),
    activity: activityQuery.data ?? null,
    isActivityLoading: activityQuery.isLoading,
    activityError: errorText(activityQuery.error),
    topApplications: topQuery.data?.data ?? [],
    isTopLoading: topQuery.isLoading,
    topError: errorText(topQuery.error),
    topN,
    setTopN,
    refetchSummary: summaryQuery.refetch,
  };
}

/** The table's sort column ids are the API's sortBy values. */
const SORT_KEYS: readonly ApplicationSortBy[] = [
  "name",
  "institution",
  "requests",
  "successRate",
  "fallback",
  "fallbackRate",
];
const isSortBy = (key: string): key is ApplicationSortBy => (SORT_KEYS as readonly string[]).includes(key);

/** The Applications table: search, Show filter, sort and paging all on the server. */
export function useApplicationsTable({ tenantId, period, refreshNonce }: ScopeArgs) {
  const scope = tenantId?.trim() || null;
  const [search, setSearch] = useState("");
  const [show, setShow] = useState<ApplicationShowFilter>("all");
  const [sort, setSort] = useState<DataTableSortState>({ ...TABLE.DEFAULT_SORT });
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState<number>(TABLE.PAGE_SIZE);

  const sortBy: ApplicationSortBy = isSortBy(sort.key) ? sort.key : "requests";

  const listQuery = useQuery({
    queryKey: [QUERY.LIST, scope, ...periodQueryKeyParts(period), search.trim(), show, sortBy, sort.direction, page, pageSize, refreshNonce],
    queryFn: () =>
      fetchApplicationUsageList({
        tenantId: scope,
        period,
        search,
        show,
        sortBy,
        sortOrder: sort.direction,
        limit: pageSize,
        offset: (page - 1) * pageSize,
      }),
    ...meteringQueryDefaults,
  });

  // Changing the search, filter, sort or page size starts again from the first page.
  const changeSearch = useCallback((value: string) => {
    setSearch(value);
    setPage(1);
  }, []);
  const changeShow = useCallback((value: ApplicationShowFilter) => {
    setShow(value);
    setPage(1);
  }, []);
  const changeSort = useCallback((next: DataTableSortState) => {
    setSort(next);
    setPage(1);
  }, []);
  const changePageSize = useCallback((size: number) => {
    setPageSize(size);
    setPage(1);
  }, []);
  const clearFilters = useCallback(() => {
    setSearch("");
    setShow("all");
    setPage(1);
  }, []);

  const rows = listQuery.data?.data ?? [];
  const total = listQuery.data?.total ?? 0;
  const hasActiveFilters = Boolean(search.trim()) || show !== "all";

  return {
    rows,
    total,
    isLoading: listQuery.isLoading,
    isFetching: listQuery.isFetching,
    error: errorText(listQuery.error),
    refetch: listQuery.refetch,
    search,
    changeSearch,
    show,
    changeShow,
    sort,
    changeSort,
    page,
    setPage,
    pageSize,
    changePageSize,
    hasActiveFilters,
    clearFilters,
  };
}
