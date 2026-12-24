import { Box, Flex, Heading, Text } from "@chakra-ui/react";
import React, { useMemo } from "react";
import { USAGE_APPLICATIONS } from "../../config/usageApplicationsConstants";
import type { useApplicationsTable } from "../../hooks/useApplicationsTab";
import type { ApplicationShowFilter, ApplicationUsageListItem } from "../../types/applicationUsage";
import { applicationTag } from "../../utils/usageApplicationsModel";
import { formatCount, formatPct } from "../../utils/usageBudgetFormat";
import DataTable, { type DataTableColumn, type DataTableFilterDef } from "../common/table";
import { NUM } from "../usage-budget/BudgetPrimitives";
import { CountShareCell, NoRequestsDash, RequestHealthCell, RowTag } from "./ApplicationsPrimitives";

const { COPY, TABLE, SHOW_OPTIONS } = USAGE_APPLICATIONS;

type TableState = ReturnType<typeof useApplicationsTable>;

interface ApplicationsTableProps {
  table: TableState;
  /** All Institutions: an Institution column, and search covers institution names. */
  isAllInstitutions: boolean;
  /** Applications in scope, whatever the filters (empty vs no-match message). */
  unfilteredCount: number | undefined;
  onOpen: (row: ApplicationUsageListItem) => void;
}

const isShowFilter = (v: string): v is ApplicationShowFilter => SHOW_OPTIONS.some((o) => o.value === v);

const rowKey = (r: ApplicationUsageListItem) => `${r.tenantId ?? "-"}:${r.applicationId}`;

function buildColumns(isAllInstitutions: boolean): DataTableColumn<ApplicationUsageListItem>[] {
  const columns: DataTableColumn<ApplicationUsageListItem>[] = [
    {
      id: "name",
      header: COPY.COL_APPLICATION,
      sortable: true,
      width: isAllInstitutions ? "26%" : "36%",
      cell: (r) => {
        const tag = applicationTag(r);
        return (
          <Box minW={0}>
            <Flex align="center" wrap="wrap" rowGap={1}>
              <Text fontSize="sm" fontWeight="semibold" color="blue.700" noOfLines={1} title={r.name}>
                {r.name}
              </Text>
              {tag ? <RowTag label={tag} /> : null}
            </Flex>
            {r.domain ? (
              <Text fontSize="xs" color="gray.500" noOfLines={1}>
                {r.domain}
              </Text>
            ) : null}
          </Box>
        );
      },
    },
  ];

  if (isAllInstitutions) {
    columns.push({
      id: "institution",
      header: COPY.COL_INSTITUTION,
      sortable: true,
      width: "18%",
      // Plain text: the whole row opens the application, so nothing here may look like a separate link.
      cell: (r) => (
        <Text fontSize="sm" color="gray.700" noOfLines={1} title={r.institutionName ?? undefined}>
          {r.institutionName ?? "—"}
        </Text>
      ),
    });
  }

  columns.push(
    {
      id: "requests",
      header: COPY.COL_REQUESTS,
      tip: isAllInstitutions ? COPY.COL_REQUESTS_TIP_ALL : COPY.COL_REQUESTS_TIP_ONE,
      sortable: true,
      align: "right",
      width: "14%",
      cell: (r) => (
        <CountShareCell
          count={r.requests.count}
          percentage={r.requests.percentage}
          suffix={isAllInstitutions ? COPY.OF_TOTAL : COPY.OF_INSTITUTION_REQUESTS}
        />
      ),
    },
    {
      id: "successRate",
      header: COPY.COL_HEALTH,
      tip: COPY.COL_HEALTH_TIP,
      sortable: true,
      width: isAllInstitutions ? "28%" : "36%",
      cell: (r) => <RequestHealthCell successful={r.successful} failed={r.failed} />,
    },
    {
      // Count over rate in one cell, like Total Requests; sorts on the count.
      id: "fallback",
      header: COPY.COL_FALLBACK,
      tip: COPY.COL_FALLBACK_TIP,
      sortable: true,
      align: "right",
      width: "14%",
      cell: (r) =>
        r.requests.count === 0 ? (
          <NoRequestsDash />
        ) : (
          <Box textAlign="right" sx={NUM}>
            <Text fontSize="sm" fontWeight="semibold" color="gray.800">
              {formatCount(r.fallback.count)}
            </Text>
            <Text fontSize="xs" color="gray.500">
              {COPY.FALLBACK_RATE(formatPct(r.fallback.rate))}
            </Text>
          </Box>
        ),
    },
  );
  return columns;
}

/** Every application in scope: requests, request health and fallback in the period. */
const ApplicationsTable: React.FC<ApplicationsTableProps> = ({
  table,
  isAllInstitutions,
  unfilteredCount,
  onOpen,
}) => {
  const columns = useMemo(() => buildColumns(isAllInstitutions), [isAllInstitutions]);

  const { show, changeShow } = table;
  const filterDefs = useMemo<DataTableFilterDef[]>(
    () => [
      {
        id: "show",
        label: COPY.SHOW_FILTER,
        hideLabel: true,
        param: "show",
        type: "select",
        value: show,
        onChange: (v) => changeShow(isShowFilter(v) ? v : "all"),
        options: SHOW_OPTIONS.map((o) => ({ label: o.label, value: o.value })),
      },
    ],
    [show, changeShow],
  );

  const searchLabel = isAllInstitutions ? COPY.SEARCH_ALL : COPY.SEARCH_ONE;

  return (
    <Box as="section" aria-labelledby="applications-table">
      <Box mb={3}>
        <Heading as="h2" id="applications-table" size="sm" color="gray.800" fontWeight="semibold">
          {COPY.TABLE_TITLE}
        </Heading>
        <Text fontSize="sm" color="gray.500">
          {COPY.TABLE_SUBTITLE}
        </Text>
      </Box>
      <DataTable<ApplicationUsageListItem>
        layout="admin"
        toolbarAttached
        items={table.rows}
        columns={columns}
        getRowKey={rowKey}
        onRowClick={onOpen}
        rowAriaLabel={(r) => COPY.OPEN_APPLICATION(r.name)}
        isLoading={table.isLoading}
        loadingMessage={COPY.LOADING}
        emptyMessage={isAllInstitutions ? COPY.EMPTY_ALL : COPY.EMPTY_ONE}
        noResultsMessage={COPY.NO_MATCH}
        unfilteredCount={unfilteredCount}
        hasActiveFilters={table.hasActiveFilters}
        onClearFilters={table.clearFilters}
        sort={table.sort}
        onSortChange={table.changeSort}
        paginate="server"
        paginationPosition="bottom"
        initialPageSize={table.pageSize}
        pageSizeOptions={TABLE.PAGE_SIZE_OPTIONS}
        serverPagination={{
          page: table.page,
          pageSize: table.pageSize,
          totalItems: table.total,
          onPageChange: table.setPage,
          onPageSizeChange: table.changePageSize,
          pageSizeOptions: TABLE.PAGE_SIZE_OPTIONS,
        }}
        maxHeight="none"
        search={{
          label: searchLabel,
          hideLabel: true,
          value: table.search,
          onChange: table.changeSearch,
          placeholder: searchLabel,
          debounceMs: TABLE.SEARCH_DEBOUNCE_MS,
        }}
        filterDefs={filterDefs}
      />
    </Box>
  );
};

export default ApplicationsTable;
