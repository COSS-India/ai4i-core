import { Box, Flex, HStack, Heading, Text } from "@chakra-ui/react";
import React, { useMemo, useState } from "react";
import { USAGE_BUDGET } from "../../config/usageBudgetConstants";
import { USAGE_APPLICATIONS, type ApiKeyActivityFilter } from "../../config/usageApplicationsConstants";
import type { ActiveCount, ApiKeyUsageItem } from "../../types/applicationUsage";
import type { BudgetStatus } from "../../types/usageBudget";
import { useTableSort } from "../../utils/tableSort";
import {
  API_KEY_SORT_ACCESSORS,
  apiKeyBudgetStatus,
  apiKeyLifecycle,
  filterApiKeys,
  formatMaskedKey,
  nonCurrentKeys,
} from "../../utils/usageApplicationsModel";
import { formatCount, formatInr, formatInrFull, formatPct } from "../../utils/usageBudgetFormat";
import DataTable, { type DataTableColumn, type DataTableFilterDef } from "../common/table";
import { ApiKeyLifecycleBadge, NUM, StatusMarker } from "../usage-budget/BudgetPrimitives";
import { CountShareCell, RequestHealthCell } from "./ApplicationsPrimitives";

const { COPY, KEY_ACTIVITY_OPTIONS } = USAGE_APPLICATIONS;
const { COLORS: BUDGET_COLORS, STATUS_LABELS, STATUS_ORDER } = USAGE_BUDGET;
const ALL = "all";

const isActivity = (v: string): v is ApiKeyActivityFilter => KEY_ACTIVITY_OPTIONS.some((o) => o.value === v);
const isStatus = (v: string): v is BudgetStatus => (STATUS_ORDER as readonly string[]).includes(v);

/** Budget status, % used and a bar; "₹600 of ₹30,000" and "₹29,400 left" under it. */
const BudgetStatusCell: React.FC<{ apiKey: ApiKeyUsageItem }> = ({ apiKey }) => {
  const status = apiKeyBudgetStatus(apiKey);
  const hasBudget = status !== "none" && apiKey.allocatedBudget.amount > 0;
  const usedPct = hasBudget ? Math.min(100, Math.max(0, apiKey.spendBudget.percentage)) : 0;
  return (
    <Box minW="210px" sx={NUM}>
      <Flex justify="space-between" align="center" gap={3}>
        <StatusMarker status={status} fontSize="xs" />
        {hasBudget ? (
          <Text fontSize="xs" color="gray.600">
            {formatPct(apiKey.spendBudget.percentage)}
          </Text>
        ) : null}
      </Flex>
      {hasBudget ? (
        <>
          <Box h="6px" my={1.5} bg={BUDGET_COLORS.TRACK} borderRadius="full" overflow="hidden" aria-hidden>
            <Box h="full" w={`${usedPct}%`} bg={BUDGET_COLORS.STATUS[status]} borderRadius="full" />
          </Box>
          <Flex justify="space-between" gap={3} fontSize="xs" color="gray.500">
            <Text as="span" title={`${formatInrFull(apiKey.spendBudget.amount)} / ${formatInrFull(apiKey.allocatedBudget.amount)}`}>
              {COPY.BUDGET_SPENT_OF(formatInr(apiKey.spendBudget.amount), formatInr(apiKey.allocatedBudget.amount))}
            </Text>
            <Text as="span">{COPY.BUDGET_LEFT(formatInr(apiKey.remainingBudget.amount))}</Text>
          </Flex>
        </>
      ) : null}
    </Box>
  );
};

const COLUMNS: DataTableColumn<ApiKeyUsageItem>[] = [
  {
    id: "name",
    header: COPY.COL_API_KEY,
    sortable: true,
    width: "26%",
    cell: (k) => (
      <Box minW={0}>
        <HStack spacing={2} minW={0}>
          <Text fontSize="sm" fontWeight="semibold" color="gray.800" noOfLines={1} title={k.keyName}>
            {k.keyName}
          </Text>
          <ApiKeyLifecycleBadge apiKey={k} />
        </HStack>
        <Text fontSize="xs" color="gray.500" sx={NUM}>
          {formatMaskedKey(k.maskedKey)}
        </Text>
      </Box>
    ),
  },
  {
    id: "requests",
    header: COPY.COL_REQUESTS,
    tip: COPY.COL_KEY_REQUESTS_TIP,
    sortable: true,
    align: "right",
    width: "16%",
    cell: (k) => <CountShareCell count={k.requests.count} percentage={k.requests.percentage} suffix={COPY.OF_APPLICATION_REQUESTS} />,
  },
  {
    id: "health",
    header: COPY.COL_HEALTH,
    tip: COPY.COL_HEALTH_TIP,
    sortable: true,
    width: "28%",
    cell: (k) => <RequestHealthCell successful={k.successful} failed={k.failed} />,
  },
  {
    id: "budget",
    header: COPY.COL_BUDGET_STATUS,
    tip: COPY.COL_BUDGET_STATUS_TIP,
    sortable: true,
    width: "30%",
    cell: (k) => <BudgetStatusCell apiKey={k} />,
  },
];

interface ApiKeyPerformanceTableProps {
  /** Current keys, plus revoked or expired keys used in the period (performanceApiKeys). */
  apiKeys: ApiKeyUsageItem[];
  activeApiKeys: ActiveCount | null;
  isLoading: boolean;
}

/** One application's API Keys: requests, request health and budget status. Revoked or expired keys carry a badge. */
const ApiKeyPerformanceTable: React.FC<ApiKeyPerformanceTableProps> = ({ apiKeys, activeApiKeys, isLoading }) => {
  const [search, setSearch] = useState("");
  const [activity, setActivity] = useState<ApiKeyActivityFilter>("all");
  const [status, setStatus] = useState<BudgetStatus | null>(null);

  const filtered = useMemo(() => filterApiKeys(apiKeys, { search, activity, status }), [apiKeys, search, activity, status]);
  const { sortedRows, sortKey, sortDirection, setSortState } = useTableSort(filtered, "requests", API_KEY_SORT_ACCESSORS, "desc");

  const filterDefs = useMemo<DataTableFilterDef[]>(
    () => [
      {
        id: "activity",
        label: COPY.KEYS_ACTIVITY_FILTER,
        hideLabel: true,
        type: "select",
        value: activity,
        onChange: (v) => setActivity(isActivity(v) ? v : "all"),
        options: KEY_ACTIVITY_OPTIONS.map((o) => ({ label: o.label, value: o.value })),
      },
      {
        id: "status",
        label: COPY.KEYS_STATUS_FILTER,
        hideLabel: true,
        type: "select",
        value: status ?? ALL,
        onChange: (v) => setStatus(isStatus(v) ? v : null),
        options: [
          { label: COPY.KEYS_STATUS_ALL, value: ALL },
          ...STATUS_ORDER.map((s) => ({ label: STATUS_LABELS[s], value: s })),
        ],
      },
    ],
    [activity, status],
  );

  const hasActiveFilters = Boolean(search.trim()) || activity !== "all" || status != null;
  const clearFilters = () => {
    setSearch("");
    setActivity("all");
    setStatus(null);
  };

  const used = useMemo(() => {
    if (activeApiKeys) return activeApiKeys;
    const current = apiKeys.filter((k) => apiKeyLifecycle(k) === "current");
    return { count: current.filter((k) => k.requests.count > 0).length, outOf: current.length, percentage: 0 };
  }, [activeApiKeys, apiKeys]);
  const nonCurrent = useMemo(() => nonCurrentKeys(apiKeys), [apiKeys]);

  return (
    <Box as="section" aria-labelledby="api-key-performance">
      <Box mb={3}>
        <Heading as="h2" id="api-key-performance" size="sm" color="gray.800" fontWeight="semibold">
          {COPY.KEYS_TITLE}
        </Heading>
        <Text fontSize="sm" color="gray.500" sx={NUM}>
          {used.outOf > 0 ? COPY.KEYS_USED(formatCount(used.count), formatCount(used.outOf)) : COPY.KEYS_NONE}
          {nonCurrent ? ` ${COPY.KEYS_NON_CURRENT(nonCurrent.count, nonCurrent.kind)}` : null}
        </Text>
      </Box>
      <DataTable<ApiKeyUsageItem>
        layout="admin"
        toolbarAttached
        items={sortedRows}
        columns={COLUMNS}
        getRowKey={(k) => String(k.keyId)}
        isLoading={isLoading}
        emptyMessage={COPY.KEYS_NONE}
        noResultsMessage={COPY.KEYS_NO_MATCH}
        unfilteredCount={apiKeys.length}
        hasActiveFilters={hasActiveFilters}
        onClearFilters={clearFilters}
        sort={{ key: sortKey, direction: sortDirection }}
        onSortChange={setSortState}
        paginate="client"
        initialPageSize={USAGE_APPLICATIONS.TABLE.PAGE_SIZE}
        pageSizeOptions={USAGE_APPLICATIONS.TABLE.PAGE_SIZE_OPTIONS}
        maxHeight="none"
        search={{
          label: COPY.KEYS_SEARCH,
          hideLabel: true,
          value: search,
          onChange: setSearch,
          placeholder: COPY.KEYS_SEARCH,
        }}
        filterDefs={filterDefs}
      />
    </Box>
  );
};

export default ApiKeyPerformanceTable;
