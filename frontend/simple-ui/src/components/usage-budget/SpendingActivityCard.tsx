import { Box, Flex, Skeleton, Text } from "@chakra-ui/react";
import React from "react";
import { USAGE_BUDGET, type BudgetLevelCopy } from "../../config/usageBudgetConstants";
import { formatBucketRange, formatInr, formatInrFull, formatSignedPct } from "../../utils/usageBudgetFormat";
import type { SpendStats } from "../../utils/usageBudgetModel";
import { Amount, BudgetSection, NUM } from "./BudgetPrimitives";
import SpendActivityChart from "./SpendActivityChart";

const { COPY } = USAGE_BUDGET;

/** Arrow per sign of the change; none when unchanged. */
const CHANGE_ARROW: Record<number, string> = { 1: "▲", [-1]: "▼" };

interface SpendingActivityCardProps {
  stats: SpendStats | null;
  isLoading: boolean;
  copy: BudgetLevelCopy;
}

/**
 * Change against the previous period of the same length. Neutral ink: more
 * spend is neither good nor bad on its own. The arrow is decoration; the sign
 * carries the direction.
 */
const SpendChange: React.FC<{ stats: SpendStats }> = ({ stats }) => {
  if (stats.previousTotal == null) return null;
  if (stats.changePct == null) {
    return (
      <Text mt={1} fontSize="sm" color="gray.500">
        {COPY.SPEND_NO_PREVIOUS}
      </Text>
    );
  }
  const arrow = CHANGE_ARROW[Math.sign(stats.changePct)] ?? "";
  return (
    <Text mt={1} fontSize="sm" color="gray.600" title={COPY.SPEND_PREVIOUS_TIP(formatInrFull(stats.previousTotal))}>
      {arrow ? (
        <Text as="span" aria-hidden mr={1} fontSize="xs">
          {arrow}
        </Text>
      ) : null}
      <Text as="span" fontWeight="semibold" color="gray.800" sx={NUM}>
        {formatSignedPct(stats.changePct)}
      </Text>{" "}
      {COPY.SPEND_VS_PREVIOUS}
    </Text>
  );
};

const SpendFigure: React.FC<{ label: string; value: string; title?: string; note?: string }> = ({ label, value, title, note }) => (
  <Box pb={1}>
    <Text fontSize="xs" color="gray.500">
      {label}
    </Text>
    <Text fontSize="md" fontWeight="semibold" color="gray.800" sx={NUM} title={title}>
      {value}
    </Text>
    {note ? (
      <Text fontSize="xs" color="gray.500">
        {note}
      </Text>
    ) : null}
  </Box>
);

/**
 * Spend in the period: the total and its change against the previous period,
 * the average and highest hour/day/week, and spend over time. Without the
 * API's spend activity, only the total and the average per day.
 */
const SpendingActivityCard: React.FC<SpendingActivityCardProps> = ({ stats, isLoading, copy }) => {
  if (isLoading || !stats) {
    return (
      <BudgetSection id="budget-spend" title={COPY.SPEND_TITLE}>
        <Skeleton h="72px" mt={4} borderRadius="md" />
      </BudgetSection>
    );
  }

  const hasSpend = stats.total > 0;
  const { granularity, highest } = stats;

  return (
    <BudgetSection id="budget-spend" title={COPY.SPEND_TITLE}>
      <Flex mt={4} gap={10} wrap="wrap" align="flex-end">
        <Box>
          <Text fontSize="sm" color="gray.600">
            {COPY.SPEND_TOTAL}
          </Text>
          <Amount value={stats.total} fontSize="3xl" fontWeight="bold" color="gray.900" lineHeight="1.2" />
          <SpendChange stats={stats} />
        </Box>
        <SpendFigure
          label={COPY.SPEND_AVERAGE(granularity)}
          value={formatInr(stats.average)}
          title={formatInrFull(stats.average)}
        />
        {highest ? (
          <SpendFigure
            label={COPY.SPEND_HIGHEST(granularity)}
            value={formatInr(highest.spend)}
            title={formatInrFull(highest.spend)}
            note={formatBucketRange(highest, granularity)}
          />
        ) : null}
      </Flex>
      {hasSpend && stats.buckets.length > 0 ? (
        <SpendActivityChart
          buckets={stats.buckets}
          granularity={granularity}
          linesTotal={stats.linesTotal}
          lineMany={copy.lineMany}
        />
      ) : null}
      {hasSpend ? null : (
        <Text mt={3} fontSize="sm" color="gray.500">
          {COPY.SPEND_EMPTY}
        </Text>
      )}
    </BudgetSection>
  );
};

export default SpendingActivityCard;
