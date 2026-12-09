import { Box, Flex, Heading, Text, Tooltip } from "@chakra-ui/react";
import React, { forwardRef, useCallback, useMemo, useState } from "react";
import { USAGE_BUDGET, type BudgetLevelCopy } from "../../config/usageBudgetConstants";
import type { BudgetLevel, BudgetStatus } from "../../types/usageBudget";
import { useTableSort } from "../../utils/tableSort";
import { formatInr } from "../../utils/usageBudgetFormat";
import {
  BUDGET_SORT_ACCESSORS,
  filterBudgetRows,
  tiersOf,
  type BudgetAssignment,
  type BudgetRow,
} from "../../utils/usageBudgetModel";
import DataTable, { type DataTableFilterDef } from "../common/table";
import { StatusLegend } from "./BudgetPrimitives";
import { buildBudgetColumns, type BudgetTableRow } from "./budgetTableColumns";

const { COPY, STATUS_LABELS, STATUS_ORDER, TABLE } = USAGE_BUDGET;

interface BudgetLinesTableProps {
  level: BudgetLevel;
  copy: BudgetLevelCopy;
  rows: BudgetRow[];
  isLoading: boolean;
  /** Owned by the parent so the risk cards can set it. */
  statusFilter: BudgetStatus | null;
  onStatusFilterChange: (status: BudgetStatus | null) => void;
  /** Changes when a risk card sets the filter, to start from the first page. */
  resetKey: number;
  /** Opens a line's own budget view; omitted for API Keys. */
  onOpen?: (row: BudgetRow) => void;
  /** Application level: how much of the budget is handed to API Keys. */
  assignment?: BudgetAssignment | null;
}

const isStatus = (v: string): v is BudgetStatus => (STATUS_ORDER as readonly string[]).includes(v);

const AssignmentSummary: React.FC<{ assignment: BudgetAssignment }> = ({ assignment }) => (
  <Box mt={1}>
    <Tooltip label={COPY.KEYS_ASSIGNED_TIP} hasArrow placement="top-start">
      <Text fontSize="sm" color="gray.600" sx={{ fontVariantNumeric: "tabular-nums" }}>
        {COPY.KEYS_ASSIGNED(formatInr(assignment.assigned), formatInr(assignment.allocated), formatInr(assignment.unassigned))}
      </Text>
    </Tooltip>
    {assignment.overAssignedBy > 0 ? (
      <Text
        role="alert"
        mt={2}
        fontSize="xs"
        color="#975A16"
        bg="#FFFAEB"
        borderWidth="1px"
        borderColor="#F6E3B4"
        borderRadius="md"
        px={2}
        py={1.5}
      >
        {COPY.KEYS_OVER_ASSIGNED(formatInr(assignment.overAssignedBy))}
      </Text>
    ) : null}
  </Box>
);

/** Budget utilisation table for any level: search, status (and tier) filters, sort, paging. */
const BudgetLinesTable = forwardRef<HTMLDivElement, BudgetLinesTableProps>(function BudgetLinesTable(
  { level, copy, rows, isLoading, statusFilter, onStatusFilterChange, resetKey, onOpen, assignment },
  ref,
) {
  const [search, setSearch] = useState("");
  const [tierId, setTierId] = useState<string>(TABLE.TIER_FILTER_ALL);
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());

  const tiers = useMemo(() => (level === "platform" ? tiersOf(rows) : []), [level, rows]);
  const filtered = useMemo(
    () =>
      filterBudgetRows(rows, {
        search,
        status: statusFilter,
        tierId: tierId === TABLE.TIER_FILTER_ALL ? null : tierId,
      }),
    [rows, search, statusFilter, tierId],
  );
  const { sortedRows, sortKey, sortDirection, setSortState } = useTableSort(filtered, "util", BUDGET_SORT_ACCESSORS, "desc");

  const items = useMemo<BudgetTableRow[]>(
    () => sortedRows.map((row) => ({ kind: "line", key: row.line.id, row })),
    [sortedRows],
  );

  const toggleTiers = useCallback((key: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }, []);

  const getSubRows = useCallback(
    (r: BudgetTableRow): BudgetTableRow[] => {
      if (r.kind !== "line" || !expanded.has(r.key) || r.row.tiers.length < 2) return [];
      const currentId = r.row.line.kind === "institution" ? r.row.line.tier?.id : undefined;
      return r.row.tiers.map((tier) => ({
        kind: "tier",
        key: `${r.key}:tier:${tier.tierId}`,
        tier,
        isCurrent: tier.tierId === currentId,
        parent: r.row,
      }));
    },
    [expanded],
  );

  const columns = useMemo(
    () => buildBudgetColumns({ level, copy, isRowClickable: Boolean(onOpen), expanded, onToggleTiers: toggleTiers }),
    [level, copy, onOpen, expanded, toggleTiers],
  );

  const filterDefs = useMemo<DataTableFilterDef[]>(() => {
    const defs: DataTableFilterDef[] = [
      {
        id: "status",
        label: COPY.STATUS_FILTER,
        hideLabel: true,
        type: "select",
        value: statusFilter ?? TABLE.STATUS_FILTER_ALL,
        onChange: (v) => onStatusFilterChange(isStatus(v) ? v : null),
        options: [
          { label: COPY.STATUS_FILTER_ALL, value: TABLE.STATUS_FILTER_ALL },
          ...STATUS_ORDER.map((s) => ({ label: STATUS_LABELS[s], value: s })),
        ],
      },
    ];
    if (level === "platform") {
      defs.push({
        id: "tier",
        label: COPY.TIER_FILTER,
        hideLabel: true,
        type: "select",
        value: tierId,
        onChange: setTierId,
        options: [{ label: COPY.TIER_FILTER_ALL, value: TABLE.TIER_FILTER_ALL }, ...tiers.map((t) => ({ label: t.name, value: t.id }))],
      });
    }
    return defs;
  }, [level, statusFilter, onStatusFilterChange, tierId, tiers]);

  const hasActiveFilters = Boolean(search.trim()) || statusFilter != null || tierId !== TABLE.TIER_FILTER_ALL;
  const clearFilters = useCallback(() => {
    setSearch("");
    setTierId(TABLE.TIER_FILTER_ALL);
    onStatusFilterChange(null);
  }, [onStatusFilterChange]);

  const headingId = `budget-table-${level}`;

  return (
    <Box ref={ref} as="section" aria-labelledby={headingId} scrollMarginTop="16px">
      <Flex justify="space-between" align="flex-start" gap={3} wrap="wrap" mb={3}>
        <Box>
          <Heading as="h2" id={headingId} size="sm" color="gray.800" fontWeight="semibold">
            {copy.tableTitle}
          </Heading>
          {assignment ? <AssignmentSummary assignment={assignment} /> : null}
          {level === "platform" && statusFilter === "none" ? (
            <Text mt={1} fontSize="sm" color="gray.600">
              {COPY.NO_BUDGET_PERIOD_NOTE}
            </Text>
          ) : null}
        </Box>
        {level === "application" ? (
          <Text fontSize="xs" color="gray.500">
            {COPY.KEY_SECRETS_NOTE}
          </Text>
        ) : null}
      </Flex>

      <DataTable<BudgetTableRow>
        key={resetKey}
        layout="admin"
        toolbarAttached
        items={items}
        columns={columns}
        getRowKey={(r) => r.key}
        getSubRows={level === "platform" ? getSubRows : undefined}
        onRowClick={onOpen ? (r) => onOpen(r.kind === "line" ? r.row : r.parent) : undefined}
        rowAriaLabel={onOpen ? (r) => `Open budget for ${(r.kind === "line" ? r.row : r.parent).line.name}` : undefined}
        isLoading={isLoading}
        loadingMessage="Loading budget…"
        emptyMessage={copy.emptyMessage}
        noResultsMessage={`${copy.noMatchTitle}. ${COPY.NO_MATCH_HINT}`}
        unfilteredCount={rows.length}
        hasActiveFilters={hasActiveFilters}
        onClearFilters={clearFilters}
        sort={{ key: sortKey, direction: sortDirection }}
        onSortChange={setSortState}
        paginate="client"
        initialPageSize={TABLE.PAGE_SIZE}
        pageSizeOptions={TABLE.PAGE_SIZE_OPTIONS}
        maxHeight="none"
        search={{
          label: copy.searchPlaceholder,
          hideLabel: true,
          value: search,
          onChange: setSearch,
          placeholder: copy.searchPlaceholder,
        }}
        filterDefs={filterDefs}
        filterToolbarRightContent={level === "application" ? undefined : <StatusLegend />}
      />
    </Box>
  );
});

export default BudgetLinesTable;
