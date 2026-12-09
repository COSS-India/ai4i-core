import { Box, Flex, Skeleton, Text } from "@chakra-ui/react";
import React from "react";
import { USAGE_BUDGET } from "../../config/usageBudgetConstants";
import { formatInr } from "../../utils/usageBudgetFormat";
import type { SpendStats } from "../../utils/usageBudgetModel";
import { Amount, BudgetSection, NUM } from "./BudgetPrimitives";

const { COPY } = USAGE_BUDGET;

interface SpendingActivityCardProps {
  stats: SpendStats | null;
  isLoading: boolean;
}

/**
 * Spend in the period: the total and the average per day, from the lines'
 * spend in the period. The trend, highest day and chart need a spend-over-time
 * API that does not exist yet.
 */
const SpendingActivityCard: React.FC<SpendingActivityCardProps> = ({ stats, isLoading }) => {
  if (isLoading || !stats) {
    return (
      <BudgetSection id="budget-spend" title={COPY.SPEND_TITLE}>
        <Skeleton h="72px" mt={4} borderRadius="md" />
      </BudgetSection>
    );
  }

  return (
    <BudgetSection id="budget-spend" title={COPY.SPEND_TITLE}>
      <Flex mt={4} gap={10} wrap="wrap" align="flex-end">
        <Box>
          <Text fontSize="sm" color="gray.600">
            {COPY.SPEND_TOTAL}
          </Text>
          <Amount value={stats.total} fontSize="3xl" fontWeight="bold" color="gray.900" lineHeight="1.2" />
        </Box>
        <Box pb={1}>
          <Text fontSize="xs" color="gray.500">
            {COPY.SPEND_AVERAGE_PER_DAY}
          </Text>
          <Text fontSize="md" fontWeight="semibold" color="gray.800" sx={NUM}>
            {formatInr(stats.averagePerDay)}
          </Text>
        </Box>
      </Flex>
      {stats.total <= 0 ? (
        <Text mt={3} fontSize="sm" color="gray.500">
          {COPY.SPEND_EMPTY}
        </Text>
      ) : null}
    </BudgetSection>
  );
};

export default SpendingActivityCard;
