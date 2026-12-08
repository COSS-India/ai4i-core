import {
  Badge,
  Box,
  Button,
  Card,
  CardBody,
  Flex,
  HStack,
  Input,
  InputGroup,
  InputLeftElement,
  Select,
  SimpleGrid,
  Tag,
  TagCloseButton,
  TagLabel,
  Text,
  VStack,
} from "@chakra-ui/react";
import { SearchIcon } from "@chakra-ui/icons";
import React, { useCallback, useMemo, useRef, useState } from "react";
import { METERING } from "../../config/meteringConstants";
import { useApplicationBudgetData } from "../../hooks/useApplicationBudgetData";
import { useNearingExhaustionPct } from "../../hooks/useNearingExhaustionPct";
import type {
  ApiKeyUsageItem,
  ApplicationUsageDetail,
  BudgetFigures,
  BudgetStatus,
} from "../../types/applicationUsage";
import type { MeteringPeriod } from "../../types/metering";
import {
  BUDGET_STATUSES,
  BUDGET_STATUS_COLOR,
  BUDGET_STATUS_LABEL,
  budgetStatusRule,
} from "../../utils/budgetStatus";
import { formatPeriodTitle } from "../../utils/meteringFormatters";
import { formatSpendMoney } from "../../utils/usageSpendHelpers";
import InfoTip from "../common/InfoTip";
import DataTable, { type DataTableColumn } from "../common/table";
import MeteringAsyncState from "./MeteringAsyncState";
import MeteringSectionCard from "./MeteringSectionCard";
import SpendActivitySection from "./SpendActivitySection";
import { BudgetCell, TenantAvatar } from "./UsageSpendCells";
import { ApiKeyStatusBadge } from "./ApplicationUsageCells";

const copy = METERING.APPLICATION_BUDGET;

/** A money figure, or a dash when there is no budget. */
const money = (amount: number | null, currency: string) =>
  amount == null ? "—" : formatSpendMoney(amount, currency);

const pct = (value: number | null) =>
  value == null ? "" : `${value.toFixed(1)}%`;

/** " (61.2%)" after a money figure, or nothing when there is no percentage. */
const withPct = (value: number | null) =>
  value == null ? "" : `(${pct(value)})`;

function BudgetStatusBadge({
  budget,
  nearingPct,
}: Readonly<{ budget: BudgetFigures; nearingPct: number }>) {
  return (
    <HStack spacing={1.5}>
      <Badge
        colorScheme={BUDGET_STATUS_COLOR[budget.status]}
        title={budgetStatusRule(budget.status, nearingPct)}
        textTransform="none"
      >
        {BUDGET_STATUS_LABEL[budget.status]}
      </Badge>
      {budget.usedPct == null ? null : (
        <Text fontSize="12px" color="gray.600">
          {`${pct(budget.usedPct)} ${copy.USED}`}
        </Text>
      )}
    </HStack>
  );
}

function BudgetOverviewCard({
  detail,
  nearingPct,
  currency,
}: Readonly<{
  detail: ApplicationUsageDetail;
  nearingPct: number;
  currency: string;
}>) {
  const { budget } = detail;
  return (
    <MeteringSectionCard
      title={copy.OVERVIEW}
      subtitle={copy.OVERVIEW_NOTE}
      sectionLabel
    >
      <HStack spacing={3} mb={4}>
        <TenantAvatar name={detail.applicationName} size="md" />
        <Text fontSize="16px" fontWeight="bold" color="gray.800">
          {detail.applicationName}
        </Text>
      </HStack>
      <Flex gap={6} direction={{ base: "column", md: "row" }}>
        <VStack align="flex-start" spacing={2} minW="200px">
          <Text fontSize="13px" color="gray.600" fontWeight="semibold">
            {copy.ALLOCATED}
          </Text>
          <Text fontSize="2xl" fontWeight="bold" color="gray.800">
            {money(budget.allocated, currency)}
          </Text>
          <BudgetStatusBadge budget={budget} nearingPct={nearingPct} />
        </VStack>
        <VStack align="stretch" spacing={2} flex={1}>
          <HStack
            justify="space-between"
            fontSize="13px"
            color="gray.600"
            flexWrap="wrap"
          >
            <Text>{`${copy.SPENT}: ${money(budget.spent, currency)} ${withPct(budget.usedPct)}`}</Text>
            <Text>{`${copy.REMAINING}: ${money(budget.remaining, currency)} ${withPct(budget.remainingPct)}`}</Text>
          </HStack>
          {budget.allocated ? (
            <BudgetCell
              limit={budget.allocated}
              spent={budget.spent}
              remaining={budget.remaining ?? 0}
              currency={currency}
            />
          ) : (
            <Text fontSize="13.5px" color="gray.500" fontStyle="italic">
              {copy.NO_BUDGET}
            </Text>
          )}
        </VStack>
      </Flex>
    </MeteringSectionCard>
  );
}

function KeyRiskCards({
  keys,
  nearingPct,
  onView,
}: Readonly<{
  keys: ApiKeyUsageItem[];
  nearingPct: number;
  onView: (status: BudgetStatus) => void;
}>) {
  const counts = useMemo(() => {
    const byStatus = Object.fromEntries(
      BUDGET_STATUSES.map((s) => [s, 0]),
    ) as Record<BudgetStatus, number>;
    for (const key of keys) byStatus[key.budget.status] += 1;
    return byStatus;
  }, [keys]);

  return (
    <MeteringSectionCard title={copy.RISK} sectionLabel>
      <SimpleGrid columns={{ base: 1, sm: 2, lg: 4 }} spacing={4}>
        {BUDGET_STATUSES.map((status) => {
          const count = counts[status];
          return (
            <Card
              key={status}
              variant="outline"
              borderColor="gray.200"
              opacity={count === 0 ? 0.55 : 1}
            >
              <CardBody py={4} px={4}>
                <HStack spacing={1.5} mb={2}>
                  <Badge
                    colorScheme={BUDGET_STATUS_COLOR[status]}
                    textTransform="none"
                  >
                    {BUDGET_STATUS_LABEL[status]}
                  </Badge>
                  <InfoTip message={budgetStatusRule(status, nearingPct)} />
                </HStack>
                <Text fontSize="xl" fontWeight="bold" color="gray.800">
                  {`${count} ${copy.OF} ${keys.length}`}
                </Text>
                {count > 0 ? (
                  <Button
                    variant="link"
                    size="sm"
                    colorScheme="blue"
                    mt={1}
                    onClick={() => onView(status)}
                  >
                    {copy.VIEW_IN_TABLE}
                  </Button>
                ) : null}
              </CardBody>
            </Card>
          );
        })}
      </SimpleGrid>
    </MeteringSectionCard>
  );
}

function ApiKeyBudgetsTable({
  detail,
  nearingPct,
  currency,
  statusFilter,
  onStatusFilterChange,
  onViewRequestPerformance,
}: Readonly<{
  detail: ApplicationUsageDetail;
  nearingPct: number;
  currency: string;
  statusFilter: BudgetStatus | null;
  onStatusFilterChange: (status: BudgetStatus | null) => void;
  onViewRequestPerformance?: () => void;
}>) {
  const [search, setSearch] = useState("");
  const cols = copy.COLUMNS;

  const rows = useMemo(() => {
    const term = search.trim().toLowerCase();
    return detail.apiKeys.filter(
      (key) =>
        (!statusFilter || key.budget.status === statusFilter) &&
        (!term ||
          key.keyName.toLowerCase().includes(term) ||
          key.maskedKey.toLowerCase().includes(term)),
    );
  }, [detail.apiKeys, search, statusFilter]);

  const columns = useMemo<DataTableColumn<ApiKeyUsageItem>[]>(
    () => [
      {
        id: "keyName",
        header: cols.KEY,
        sortable: true,
        sortAccessor: (key) => key.keyName,
        cell: (key) => (
          <VStack align="flex-start" spacing={0.5}>
            <Text fontWeight="bold" fontSize="13.5px" color="gray.800">
              {key.keyName}
            </Text>
            <Text fontSize="12px" color="gray.500" fontFamily="mono">
              {key.maskedKey}
            </Text>
            {key.isActive ? null : <ApiKeyStatusBadge isActive={false} />}
          </VStack>
        ),
      },
      {
        id: "allocated",
        header: cols.ALLOCATED,
        sortable: true,
        sortAccessor: (key) => key.budget.allocated ?? -1,
        cell: (key) => money(key.budget.allocated, currency),
      },
      {
        id: "spent",
        header: cols.SPENT,
        sortable: true,
        sortAccessor: (key) => key.budget.spent,
        cell: (key) => money(key.budget.spent, currency),
      },
      {
        id: "remaining",
        header: cols.REMAINING,
        sortable: true,
        sortAccessor: (key) => key.budget.remaining ?? Number.NEGATIVE_INFINITY,
        cell: (key) => money(key.budget.remaining, currency),
      },
      {
        id: "status",
        header: cols.STATUS,
        sortable: true,
        sortAccessor: (key) => key.budget.usedPct ?? -1,
        cell: (key) => (
          <BudgetStatusBadge budget={key.budget} nearingPct={nearingPct} />
        ),
      },
      {
        id: "periodSpend",
        header: cols.PERIOD_SPEND,
        sortable: true,
        sortAccessor: (key) => key.periodSpend,
        cell: (key) => formatSpendMoney(key.periodSpend, currency),
      },
    ],
    [cols, currency, nearingPct],
  );

  const clearFilters = () => {
    setSearch("");
    onStatusFilterChange(null);
  };

  let table: React.ReactNode;
  if (detail.apiKeys.length === 0) {
    table = (
      <Text fontSize="13.5px" color="gray.500" fontStyle="italic" py={3}>
        {copy.NO_KEYS}
      </Text>
    );
  } else if (rows.length === 0) {
    table = (
      <VStack py={8} spacing={3}>
        <Text fontSize="13.5px" color="gray.500">
          {copy.NO_MATCH}
        </Text>
        <Button size="sm" variant="outline" onClick={clearFilters}>
          {copy.CLEAR_FILTERS}
        </Button>
      </VStack>
    );
  } else {
    table = (
      <DataTable
        columns={columns}
        rows={rows}
        rowKey={(key) => key.keyId}
        defaultSortKey="status"
        defaultSortDirection="desc"
        variant="compact"
        showAsyncState={false}
      />
    );
  }

  return (
    <MeteringSectionCard
      title={copy.KEYS}
      sectionLabel
      action={
        onViewRequestPerformance ? (
          <Button
            variant="link"
            size="sm"
            colorScheme="blue"
            onClick={onViewRequestPerformance}
          >
            {copy.REQUEST_PERFORMANCE}
          </Button>
        ) : undefined
      }
    >
      {detail.keyAllocation ? (
        <HStack spacing={6} fontSize="13px" color="gray.600" mb={4}>
          <Text>{`${copy.ASSIGNED}: ${formatSpendMoney(detail.keyAllocation.assigned, currency)}`}</Text>
          <Text>{`${copy.UNASSIGNED}: ${formatSpendMoney(detail.keyAllocation.unassigned, currency)}`}</Text>
        </HStack>
      ) : null}
      <HStack spacing={3} mb={4} flexWrap="wrap">
        <InputGroup size="sm" maxW="280px">
          <InputLeftElement pointerEvents="none">
            <SearchIcon color="gray.400" />
          </InputLeftElement>
          <Input
            placeholder={copy.SEARCH}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            borderRadius="full"
          />
        </InputGroup>
        <Select
          size="sm"
          maxW="220px"
          borderRadius="full"
          value={statusFilter ?? ""}
          onChange={(e) =>
            onStatusFilterChange(
              (e.target.value || null) as BudgetStatus | null,
            )
          }
        >
          <option value="">{copy.ALL_STATUSES}</option>
          {BUDGET_STATUSES.map((status) => (
            <option key={status} value={status}>
              {BUDGET_STATUS_LABEL[status]}
            </option>
          ))}
        </Select>
        {statusFilter ? (
          <Tag
            size="md"
            borderRadius="full"
            colorScheme={BUDGET_STATUS_COLOR[statusFilter]}
          >
            <TagLabel>{BUDGET_STATUS_LABEL[statusFilter]}</TagLabel>
            <TagCloseButton onClick={() => onStatusFilterChange(null)} />
          </Tag>
        ) : null}
      </HStack>
      <Box>{table}</Box>
    </MeteringSectionCard>
  );
}

interface ApplicationBudgetDetailProps {
  tenantId: string;
  applicationId: number;
  period: MeteringPeriod;
  refreshNonce?: number;
  currency?: string;
  /** Opens the application's drill-down on the Applications tab. */
  onViewRequestPerformance?: () => void;
}

/** Budget tab drill-down for one application (Institution Admin). */
const ApplicationBudgetDetail: React.FC<ApplicationBudgetDetailProps> = ({
  tenantId,
  applicationId,
  period,
  refreshNonce = 0,
  currency = "INR",
  onViewRequestPerformance,
}) => {
  const nearingPct = useNearingExhaustionPct();
  const [statusFilter, setStatusFilter] = useState<BudgetStatus | null>(null);
  const tableRef = useRef<HTMLDivElement>(null);
  const data = useApplicationBudgetData({
    tenantId,
    applicationId,
    period,
    refreshNonce,
  });

  /** "View in table": filter the table to the status and bring it into view. */
  const viewInTable = useCallback((status: BudgetStatus) => {
    setStatusFilter(status);
    tableRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, []);
  const { detail } = data;

  return (
    <VStack align="stretch" spacing={5}>
      <MeteringAsyncState
        isLoading={data.isDetailLoading}
        isEmpty={!detail}
        errorMessage={data.detailError}
      >
        {detail ? (
          <VStack align="stretch" spacing={5}>
            <BudgetOverviewCard
              detail={detail}
              nearingPct={nearingPct}
              currency={currency}
            />
            <KeyRiskCards
              keys={detail.apiKeys}
              nearingPct={nearingPct}
              onView={viewInTable}
            />
          </VStack>
        ) : null}
      </MeteringAsyncState>
      <SpendActivitySection
        activity={data.activity}
        isLoading={data.isActivityLoading}
        errorMessage={data.activityError}
        periodTitle={formatPeriodTitle(period)}
        currency={currency}
      />
      {detail ? (
        <Box ref={tableRef}>
          <ApiKeyBudgetsTable
            detail={detail}
            nearingPct={nearingPct}
            currency={currency}
            statusFilter={statusFilter}
            onStatusFilterChange={setStatusFilter}
            onViewRequestPerformance={onViewRequestPerformance}
          />
        </Box>
      ) : null}
    </VStack>
  );
};

export default ApplicationBudgetDetail;
