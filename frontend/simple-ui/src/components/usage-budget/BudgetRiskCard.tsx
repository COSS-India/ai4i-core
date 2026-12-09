import { Box, chakra, Flex, SimpleGrid, Skeleton, Text } from "@chakra-ui/react";
import React from "react";
import { USAGE_BUDGET, type BudgetLevelCopy } from "../../config/usageBudgetConstants";
import type { BudgetStatus } from "../../types/usageBudget";
import { formatCount } from "../../utils/usageBudgetFormat";
import type { BudgetStatusCounts } from "../../utils/usageBudgetModel";
import { BudgetSection, NUM } from "./BudgetPrimitives";

const { COLORS, COPY, STATUS_LABELS, STATUS_DESCRIPTIONS, STATUS_ORDER, TABLE_STATUSES } = USAGE_BUDGET;

/** Statuses whose tile opens the table: the ones the table lists. */
const inTable = (status: BudgetStatus): boolean => (TABLE_STATUSES as readonly BudgetStatus[]).includes(status);

interface BudgetRiskCardProps {
  copy: BudgetLevelCopy;
  counts: BudgetStatusCounts | null;
  total: number;
  /** Status the table is filtered to, if any. */
  activeStatus: BudgetStatus | null;
  /** Filter the table to this status (or clear it when already active). */
  onSelect: (status: BudgetStatus) => void;
  /** Configured Nearing Exhaustion threshold (% of budget used), for the descriptions. */
  nearingPct: number;
  isLoading: boolean;
}

const TileButton = chakra("button");

const BudgetRiskCard: React.FC<BudgetRiskCardProps> = ({
  copy,
  counts,
  total,
  activeStatus,
  onSelect,
  nearingPct,
  isLoading,
}) => {
  const noun = total === 1 ? copy.lineOne : copy.lineMany;
  const caption = counts ? `${formatCount(total)} ${noun}` : undefined;

  return (
    <BudgetSection id="budget-risk" title={copy.riskTitle} caption={caption}>
      {isLoading || !counts ? (
        <Skeleton h="130px" mt={4} borderRadius="md" />
      ) : (
        <>
          <Flex
            h="8px"
            mt={4}
            gap="2px"
            bg={COLORS.TRACK}
            borderRadius="full"
            overflow="hidden"
            role="img"
            aria-label={STATUS_ORDER.map((s) => `${STATUS_LABELS[s]}: ${counts[s]}`).join(", ")}
          >
            {total > 0
              ? STATUS_ORDER.filter((s) => counts[s] > 0).map((s) => (
                  <Box key={s} w={`${(counts[s] / total) * 100}%`} bg={COLORS.STATUS[s]} title={`${STATUS_LABELS[s]}: ${counts[s]}`} />
                ))
              : null}
          </Flex>

          <SimpleGrid columns={{ base: 1, sm: 2, xl: 4 }} spacing={3} mt={4}>
            {STATUS_ORDER.map((status) => {
              const n = counts[status];
              const isZero = n === 0;
              // A count only (no link) when there's nothing to show or the table doesn't list this status.
              const canOpen = !isZero && inTable(status);
              const isActive = activeStatus === status;
              const tile = COLORS.TILE[status];
              return (
                <TileButton
                  key={status}
                  type="button"
                  onClick={() => onSelect(status)}
                  disabled={!canOpen}
                  aria-pressed={isActive}
                  aria-label={`${STATUS_LABELS[status]}: ${COPY.COUNT_OF(formatCount(n), formatCount(total), noun)}. ${
                    canOpen ? COPY.VIEW_IN_TABLE : ""
                  }`}
                  textAlign="left"
                  display="flex"
                  flexDirection="column"
                  gap="2px"
                  minH="112px"
                  px={3.5}
                  py={3}
                  borderRadius="lg"
                  borderWidth="1px"
                  borderLeftWidth="3px"
                  bg={isZero ? "white" : tile.bg}
                  borderColor={isZero ? "#E2E8F0" : tile.border}
                  borderLeftColor={isZero ? "#E2E8F0" : COLORS.STATUS[status]}
                  boxShadow={isActive ? `inset 0 0 0 2px ${COLORS.ACTIVE_RING}` : undefined}
                  cursor={canOpen ? "pointer" : "default"}
                  transition="background 0.15s"
                  _hover={canOpen ? { bg: tile.hover } : undefined}
                  _focusVisible={{ outline: `2px solid ${COLORS.ACTIVE_RING}`, outlineOffset: "2px" }}
                  _disabled={{ opacity: 1 }}
                >
                  <Text fontSize="sm" fontWeight="medium" color="gray.800">
                    {STATUS_LABELS[status]}
                  </Text>
                  <Text fontSize="xs" color="#64748B" lineHeight="short">
                    {STATUS_DESCRIPTIONS[status](nearingPct)}
                  </Text>
                  <Flex align="baseline" gap={1.5} mt={1} sx={NUM}>
                    <Text fontSize="2xl" fontWeight="semibold" lineHeight="1.2" color={isZero ? COLORS.ZERO_TILE_VALUE : tile.value}>
                      {formatCount(n)}
                    </Text>
                    <Text fontSize="sm" color="gray.600">
                      of {formatCount(total)} {noun}
                    </Text>
                  </Flex>
                  {canOpen ? (
                    <Text mt="auto" pt={1} fontSize="xs" fontWeight="semibold" color={COLORS.ACTIVE_RING}>
                      {isActive ? COPY.SHOWING_STATUS : COPY.VIEW_IN_TABLE}
                    </Text>
                  ) : null}
                </TileButton>
              );
            })}
          </SimpleGrid>
        </>
      )}
    </BudgetSection>
  );
};

export default BudgetRiskCard;
