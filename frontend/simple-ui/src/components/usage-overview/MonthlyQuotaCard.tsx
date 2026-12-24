import {
  Alert,
  AlertIcon,
  Badge,
  Box,
  Card,
  CardBody,
  CardHeader,
  Flex,
  HStack,
  Select,
  SimpleGrid,
  Skeleton,
  Text,
  Tooltip,
  chakra,
} from "@chakra-ui/react";
import React, { useState } from "react";
import { formatModelTaskTypeLabel } from "../../config/constants";
import { USAGE_OVERVIEW } from "../../config/usageOverviewConstants";
import type { InstitutionQuota, InstitutionQuotaItem, QuotaStatus, QuotaTier } from "../../types/usageOverview";
import { shortUnitLabel } from "../../utils/usageSpendHelpers";
import {
  formatBillingMonthLong,
  formatQuotaAmount,
  formatQuotaPercents,
  formatQuotaResetDate,
  joinNames,
  quotaBarWidth,
  quotaRemaining,
  quotaStatus,
} from "../../utils/usageOverview";
import { NUM } from "../usage-budget/BudgetPrimitives";

const { QUOTA, ALERT, COLORS, QUOTA_NEARING_PCT } = USAGE_OVERVIEW;
const LEGEND: QuotaStatus[] = ["exhausted", "nearing", "within"];

const statusOf = (item: InstitutionQuotaItem) => quotaStatus(item, QUOTA_NEARING_PCT);

const QuotaTile: React.FC<{ item: InstitutionQuotaItem }> = ({ item }) => {
  const status = statusOf(item);
  const colors = COLORS.QUOTA[status];
  const unit = shortUnitLabel(item.unit);
  const name = formatModelTaskTypeLabel(item.taskType);
  const pct = formatQuotaPercents(item);
  const width = quotaBarWidth(item);
  const used = formatQuotaAmount(item.used);
  const remaining = formatQuotaAmount(quotaRemaining(item));
  const quota = formatQuotaAmount(item.quota);

  return (
    <Box border="1px solid" borderColor={colors.border} bg={colors.bg} borderRadius="md" px={4} py={3} sx={NUM}>
      <Flex justify="space-between" align="baseline" gap={2} wrap="wrap">
        <Text fontSize="sm" fontWeight="semibold" color="gray.800">
          {name}
          <chakra.span fontWeight="medium" color={colors.text}>
            {" · "}
            {QUOTA.STATUS[status]}
          </chakra.span>
        </Text>
        <Text fontSize="xs" color="gray.500">
          {QUOTA.QUOTA}{" "}
          <chakra.span fontWeight="semibold" color="gray.700">
            {quota} {unit}
          </chakra.span>
        </Text>
      </Flex>
      <Flex justify="space-between" fontSize="xs" color="gray.600" mt={2}>
        <Text>
          <chakra.span fontWeight="semibold" color="gray.800">{used}</chakra.span> {QUOTA.USED}
        </Text>
        <Text textAlign="right">
          <chakra.span fontWeight="semibold" color="gray.800">{remaining}</chakra.span> {QUOTA.REMAINING}
        </Text>
      </Flex>
      <Tooltip label={`${name}: ${used} of ${quota} ${unit} ${QUOTA.USED} · ${remaining} ${unit} ${QUOTA.REMAINING}`} hasArrow openDelay={150}>
        <Box
          role="progressbar"
          aria-label={`${name} quota ${QUOTA.USED}`}
          aria-valuenow={Math.round(width)}
          aria-valuemin={0}
          aria-valuemax={100}
          h="6px"
          borderRadius="full"
          bg={colors.track}
          overflow="hidden"
          my={2}
        >
          <Box h="full" w={`${width}%`} bg={colors.bar} borderRadius="full" />
        </Box>
      </Tooltip>
      <Flex justify="space-between" fontSize="xs" color="gray.500">
        <Text>{pct.used} {QUOTA.USED}</Text>
        <Text textAlign="right">{pct.remaining} {QUOTA.REMAINING}</Text>
      </Flex>
    </Box>
  );
};

const QuotaLegend: React.FC = () => (
  <HStack spacing={4} aria-label={QUOTA.LEGEND_LABEL} flexWrap="wrap">
    {LEGEND.map((status) => (
      <HStack key={status} spacing={1.5}>
        <Box w="10px" h="10px" borderRadius="2px" bg={COLORS.QUOTA[status].bar} aria-hidden="true" />
        <Text fontSize="xs" color="gray.600">{QUOTA.STATUS[status]}</Text>
      </HStack>
    ))}
  </HStack>
);

/**
 * The current Tier's name when it is the only Tier this month; otherwise a
 * dropdown of the Tiers held this month. Without a current Tier, the dropdown
 * opens on "No current Tier" (the No Tier message), with earlier Tiers to pick.
 */
const TierPicker: React.FC<{ tiers: QuotaTier[]; selected: QuotaTier | null; onSelect: (tierId: string) => void }> = ({
  tiers,
  selected,
  onSelect,
}) => {
  const hasCurrent = tiers.some((t) => t.isCurrent);
  if (tiers.length === 0) return null;
  if (tiers.length === 1 && hasCurrent && selected) {
    return (
      <Tooltip label={QUOTA.TIER_TIP} hasArrow openDelay={150}>
        <Badge colorScheme="blue" variant="subtle" textTransform="none" fontWeight="semibold">
          {selected.tierName}
        </Badge>
      </Tooltip>
    );
  }
  return (
    <Select
      size="sm"
      w="auto"
      maxW="280px"
      borderRadius="md"
      aria-label={QUOTA.TIER_SELECT_LABEL}
      value={selected?.tierId ?? ""}
      onChange={(e) => onSelect(e.target.value)}
    >
      {hasCurrent ? null : <option value="">{QUOTA.NO_CURRENT_TIER}</option>}
      {tiers.map((tier) => (
        <option key={tier.tierId} value={tier.tierId}>
          {tier.tierName}
          {tier.isCurrent ? QUOTA.CURRENT_SUFFIX : ""}
        </option>
      ))}
    </Select>
  );
};

interface MonthlyQuotaCardProps {
  quota: InstitutionQuota | undefined;
  isLoading: boolean;
  isError: boolean;
}

/**
 * Quota per task type this billing month, for the current Tier by default or
 * any other Tier held this month. Not affected by the period.
 */
const MonthlyQuotaCard: React.FC<MonthlyQuotaCardProps> = ({ quota, isLoading, isError }) => {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const tiers = quota?.tiers ?? [];
  // The current Tier unless the user picked another that is still in the data;
  // none without a current Tier, so the No Tier message shows first.
  const selected = tiers.find((t) => t.tierId === selectedId) ?? tiers.find((t) => t.isCurrent) ?? null;
  const month = quota ? formatBillingMonthLong(quota.billingMonth) : null;
  const resets = quota ? formatQuotaResetDate(quota.billingMonth) : null;

  let body: React.ReactNode;
  if (isLoading) {
    body = (
      <SimpleGrid columns={{ base: 1, md: 2, xl: 3 }} spacing={3}>
        {[0, 1, 2].map((i) => <Skeleton key={i} h="104px" borderRadius="md" />)}
      </SimpleGrid>
    );
  } else if (isError || !quota) {
    body = <Text fontSize="sm" color="gray.500">{QUOTA.LOAD_FAILED}</Text>;
  } else if (!selected) {
    body = <Text fontSize="sm" color="gray.500">{QUOTA.NO_TIER}</Text>;
  } else if (selected.items.length === 0) {
    body = <Text fontSize="sm" color="gray.500">{QUOTA.NO_QUOTAS}</Text>;
  } else {
    body = (
      <SimpleGrid columns={{ base: 1, md: 2, xl: 3 }} spacing={3}>
        {selected.items.map((item) => <QuotaTile key={item.taskType} item={item} />)}
      </SimpleGrid>
    );
  }

  return (
    <Card variant="outline" borderColor="gray.200" bg="white" shadow="sm" as="section" aria-label={QUOTA.TITLE}>
      <CardHeader pb={2}>
        <Flex justify="space-between" align="flex-start" gap={3} wrap="wrap">
          <Box>
            <HStack spacing={3} flexWrap="wrap">
              <Text fontSize="sm" fontWeight="semibold" color="gray.600">{QUOTA.TITLE}</Text>
              <TierPicker tiers={tiers} selected={selected} onSelect={setSelectedId} />
            </HStack>
            {month && resets && selected ? (
              <Text fontSize="xs" color="gray.500" mt={1}>{QUOTA.META(month, resets)}</Text>
            ) : null}
            {selected && !selected.isCurrent ? (
              <Text fontSize="xs" color="orange.600" mt={1} maxW="560px">
                {tiers.some((t) => t.isCurrent) ? QUOTA.EARLIER_TIER_NOTE : QUOTA.EARLIER_TIER_NOTE_NO_CURRENT}
              </Text>
            ) : null}
          </Box>
          {selected && selected.items.length > 0 ? <QuotaLegend /> : null}
        </Flex>
      </CardHeader>
      <CardBody pt={2}>{body}</CardBody>
    </Card>
  );
};

/**
 * Shown above the KPIs once any quota of the current Tier reaches the Nearing
 * Exhaustion threshold — the quota that can block new requests.
 */
export const QuotaAlert: React.FC<{ quota: InstitutionQuota | undefined }> = ({ quota }) => {
  const current = quota?.tiers.find((t) => t.isCurrent);
  if (!quota || !current) return null;
  const names = (status: QuotaStatus) =>
    current.items.filter((i) => statusOf(i) === status).map((i) => formatModelTaskTypeLabel(i.taskType));
  const exhausted = names("exhausted");
  const nearing = names("nearing");
  if (exhausted.length === 0 && nearing.length === 0) return null;
  const resets = formatQuotaResetDate(quota.billingMonth);

  return (
    <Alert status={exhausted.length ? "error" : "warning"} variant="subtle" borderRadius="md" fontSize="sm" alignItems="flex-start">
      <AlertIcon />
      <Text>
        {exhausted.length ? <chakra.span fontWeight="semibold">{ALERT.EXHAUSTED(joinNames(exhausted))} </chakra.span> : null}
        {nearing.length ? <>{ALERT.NEARING(joinNames(nearing), exhausted.length > 0)} </> : null}
        {exhausted.length ? ALERT.BLOCKED(resets) : ALERT.RESETS(resets)}
      </Text>
    </Alert>
  );
};

export default MonthlyQuotaCard;
