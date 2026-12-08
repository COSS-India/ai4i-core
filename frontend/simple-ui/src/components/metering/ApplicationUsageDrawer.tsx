import {
  Alert,
  AlertDescription,
  AlertIcon,
  Box,
  Center,
  Drawer,
  DrawerBody,
  DrawerCloseButton,
  DrawerContent,
  DrawerHeader,
  DrawerOverlay,
  HStack,
  Spinner,
  Text,
  VStack,
} from "@chakra-ui/react";
import React, { useMemo } from "react";
import { METERING } from "../../config/meteringConstants";
import type { ApplicationUsageDetail } from "../../types/applicationUsage";
import { formatSpendMoney, formatSpendMoneyExact } from "../../utils/usageSpendHelpers";
import DataTable, { type DataTableColumn } from "../common/table";
import {
  AllocatedPctPill,
  ApiKeyStatusBadge,
  ApplicationRemainingCell,
  ApplicationSpendCell,
  PeriodSpendCell,
} from "./ApplicationUsageCells";
import { BudgetCell, TenantAvatar } from "./UsageSpendCells";

interface ApplicationUsageDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  detail: ApplicationUsageDetail | null;
  /** Selected period, e.g. "Last 7 days". */
  periodTitle: string;
  isLoading: boolean;
  errorMessage?: string | null;
  currency?: string;
}

const CARD_BG = "#eef3fb";

type ApiKeyRow = ApplicationUsageDetail["apiKeys"][number];

/** `amount` as a % of `of`; 0 when there is nothing to divide by. */
const pctOf = (amount: number, of: number | null): number => (of ? (amount / of) * 100 : 0);

const ApplicationUsageDrawer: React.FC<ApplicationUsageDrawerProps> = ({
  isOpen,
  onClose,
  detail,
  periodTitle,
  isLoading,
  errorMessage = null,
  currency = "INR",
}) => {
  const copy = METERING.APPLICATION_USAGE;
  const tips = copy.TOOLTIPS;
  const cols = copy.TABLE;

  const periodTotal = useMemo(
    () => detail?.apiKeys.reduce((sum, key) => sum + key.periodSpend, 0) ?? 0,
    [detail],
  );

  const apiKeyColumns = useMemo<DataTableColumn<ApiKeyRow>[]>(() => {
    if (!detail) return [];
    return [
      {
        id: "keyName",
        header: cols.API_KEY,
        width: "22%",
        minWidth: "120px",
        sortable: true,
        sortAccessor: (key) => key.keyName ?? "",
        cell: (key) => (
          <>
            <Text fontWeight="bold" fontSize="13.5px" color="gray.800">
              {key.keyName}
            </Text>
            <ApiKeyStatusBadge isActive={key.isActive} />
          </>
        ),
        footer: (
          <Text fontWeight="extrabold" fontSize="13px" color="gray.800">
            Total
          </Text>
        ),
      },
      {
        id: "allocated",
        header: cols.ALLOCATED_SHORT,
        hint: tips.API_KEY_ALLOCATED,
        width: "18%",
        sortable: true,
        sortAccessor: (key) => key.budget.allocated ?? 0,
        cell: (key) => {
          const keyLimit = key.budget.allocated ?? 0;
          const keyHasBudget = keyLimit > 0;
          return keyHasBudget ? (
            <Text fontSize="13px" fontWeight="bold" color="gray.800">
              {formatSpendMoney(keyLimit, currency)}
              <AllocatedPctPill pct={pctOf(keyLimit, detail.budget.allocated)} />
            </Text>
          ) : (
            <Text fontSize="12px" color="gray.500" fontStyle="italic">
              {cols.NO_BUDGET}
            </Text>
          );
        },
        footer: (
          <Text fontWeight="extrabold" fontSize="13px" color="gray.800">
            {formatSpendMoney(detail.budget.allocated ?? 0, currency)}
          </Text>
        ),
      },
      {
        id: "periodSpend",
        header: cols.PERIOD_SPEND_SHORT,
        hint: tips.API_KEY_PERIOD_SPEND,
        width: "16%",
        sortable: true,
        sortAccessor: (key) => key.periodSpend,
        cell: (key) => (
          <PeriodSpendCell
            amount={key.periodSpend}
            percentage={pctOf(key.periodSpend, key.budget.allocated)}
            currency={currency}
            hasBudget={(key.budget.allocated ?? 0) > 0}
            ofAllocationLabel={cols.PERIOD_OF_ALLOCATION}
          />
        ),
        footer: (
          <Text fontWeight="extrabold" fontSize="13px" color="gray.800">
            {formatSpendMoneyExact(periodTotal, currency)}
          </Text>
        ),
      },
      {
        id: "spend",
        header: cols.SPEND_SHORT,
        hint: tips.API_KEY_SPEND,
        width: "26%",
        sortable: true,
        sortAccessor: (key) => key.budget.spent,
        cell: (key) => {
          const keyHasBudget = (key.budget.allocated ?? 0) > 0;
          return (
            <ApplicationSpendCell
              spent={key.budget.spent}
              remaining={key.budget.remaining ?? 0}
              pctUsed={pctOf(key.budget.spent, key.budget.allocated)}
              currency={currency}
              hasBudget={keyHasBudget}
              noBudgetLabel={cols.NO_BUDGET}
              minWidth="140px"
            />
          );
        },
        footer: (
          <Text fontWeight="extrabold" fontSize="13px" color="gray.800">
            {formatSpendMoney(detail.budget.spent, currency)}
          </Text>
        ),
      },
      {
        id: "remaining",
        header: cols.REMAINING_SHORT,
        hint: tips.API_KEY_REMAINING,
        width: "18%",
        sortable: true,
        sortAccessor: (key) => key.budget.remaining ?? 0,
        cell: (key) => {
          const keyRemaining = key.budget.remaining ?? 0;
          return (
            <ApplicationRemainingCell
              remaining={keyRemaining}
              pctOfAllocation={pctOf(keyRemaining, key.budget.allocated)}
              currency={currency}
              hasBudget={(key.budget.allocated ?? 0) > 0}
              ofAllocationLabel={cols.REMAINING_OF_KEY_ALLOCATION}
            />
          );
        },
        footer: (
          <Text fontWeight="extrabold" fontSize="13px" color="gray.800">
            {formatSpendMoney(detail.budget.remaining ?? 0, currency)}
          </Text>
        ),
      },
    ];
  }, [cols, currency, detail, periodTotal, tips]);

  let body: React.ReactNode = null;
  if (isLoading && !detail) {
    body = (
      <Center py={12}>
        <Spinner />
      </Center>
    );
  } else if (errorMessage) {
    body = (
      <Alert status="error" borderRadius="md" fontSize="sm">
        <AlertIcon />
        <AlertDescription>{errorMessage}</AlertDescription>
      </Alert>
    );
  } else if (detail) {
    const limit = detail.budget.allocated ?? 0;
    const spent = detail.budget.spent;
    const remaining = detail.budget.remaining ?? 0;
    const hasBudget = limit > 0;

    body = (
      <VStack align="stretch" spacing={5}>
        <HStack spacing={3} pt={1}>
          <TenantAvatar name={detail.applicationName} size="md" />
          <Text fontSize="16px" fontWeight="bold" color="gray.800">
            {detail.applicationName}
          </Text>
        </HStack>

        <Box>
          <Text fontSize="13px" color="gray.500" fontWeight="bold" mb="10px">
            {METERING.USAGE_SPEND.BUDGET}
          </Text>
          <Box
            bg={CARD_BG}
            borderRadius="12px"
            borderWidth="1px"
            borderColor="gray.200"
            p="18px 20px"
            opacity={isLoading ? 0.55 : 1}
          >
            {hasBudget ? (
              <BudgetCell
                limit={limit}
                spent={spent}
                remaining={remaining}
                currency={currency}
              />
            ) : (
              <Text fontSize="13.5px" color="gray.500" fontStyle="italic">
                {copy.DRAWER_NO_BUDGET}
              </Text>
            )}
          </Box>
        </Box>

        <Box>
          <HStack justify="space-between" align="baseline" mb="10px">
            <Text fontSize="13px" color="gray.500" fontWeight="bold">
              {copy.DRAWER_PERIOD_SPEND}
            </Text>
            <Text fontSize="12px" color="gray.500">
              {periodTitle}
            </Text>
          </HStack>
          <Box
            bg={CARD_BG}
            borderRadius="12px"
            borderWidth="1px"
            borderColor="gray.200"
            p="18px 20px"
            opacity={isLoading ? 0.55 : 1}
          >
            <PeriodSpendCell
              amount={periodTotal}
              percentage={pctOf(periodTotal, limit)}
              currency={currency}
              hasBudget={hasBudget}
              ofAllocationLabel={cols.PERIOD_OF_ALLOCATION}
            />
          </Box>
        </Box>

        <Box position="relative" opacity={isLoading ? 0.55 : 1}>
          {isLoading ? (
            <Center position="absolute" inset={0} zIndex={1}>
              <Spinner size="sm" />
            </Center>
          ) : null}
          <Text fontSize="13px" color="gray.500" fontWeight="bold" mb="10px">
            {copy.DRAWER_SPEND_BY_API_KEY}
          </Text>
          {detail.apiKeys.length === 0 ? (
            <Text fontSize="13.5px" color="gray.500" fontStyle="italic" py={3}>
              {copy.DRAWER_NO_KEYS}
            </Text>
          ) : (
            <DataTable
              columns={apiKeyColumns}
              rows={detail.apiKeys}
              rowKey={(key) => key.keyId}
              defaultSortKey="keyName"
              defaultSortDirection="asc"
              showFooter
              variant="compact"
              borderRadius="10px"
              theadBg="#FAFBFD"
              showAsyncState={false}
            />
          )}
        </Box>
      </VStack>
    );
  }

  return (
    <Drawer isOpen={isOpen} placement="right" onClose={onClose} size="lg">
      <DrawerOverlay bg="rgba(15,23,42,0.35)" />
      <DrawerContent maxW={{ base: "100%", sm: "560px", md: "760px" }}>
        <DrawerCloseButton top={4} right={4} />
        <DrawerHeader fontSize="19px" fontWeight="extrabold" pb={2} pt={6}>
          {copy.DRAWER_TITLE}
        </DrawerHeader>
        <DrawerBody pb={10}>{body}</DrawerBody>
      </DrawerContent>
    </Drawer>
  );
};

export default ApplicationUsageDrawer;
