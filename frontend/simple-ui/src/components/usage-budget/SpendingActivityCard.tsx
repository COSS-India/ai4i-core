import { Box, Flex, Skeleton, Stack, Text, visuallyHiddenStyle } from "@chakra-ui/react";
import React from "react";
import { USAGE_BUDGET, type BudgetLevelCopy } from "../../config/usageBudgetConstants";
import { formatBucketRange, formatBucketTick, formatInr, formatInrFull, formatPct } from "../../utils/usageBudgetFormat";
import type { SpendStats } from "../../utils/usageBudgetModel";
import { Amount, BudgetSection, NUM } from "./BudgetPrimitives";
import SpendActivityChart from "./SpendActivityChart";

const { COPY } = USAGE_BUDGET;

/** Width of the figures column beside the chart, from lg up. */
const FIGURES_WIDTH = { lg: "260px", xl: "320px" };

interface SpendingActivityCardProps {
  stats: SpendStats | null;
  isLoading: boolean;
  copy: BudgetLevelCopy;
}

/**
 * Change against the previous period of the same length: "↑ 25% · Prev ₹32,000".
 * Neutral ink: more spend is neither good nor bad on its own. The arrow carries
 * the direction on screen; screen readers hear "Up" / "Down" instead.
 */
const SpendChange: React.FC<{ stats: SpendStats }> = ({ stats }) => {
  if (stats.previousTotal == null) return null;
  if (stats.changePct == null) {
    return (
      <Text mt={1} fontSize="sm" color="neutral.500">
        {COPY.SPEND_NO_PREVIOUS}
      </Text>
    );
  }
  const direction = Math.sign(stats.changePct);
  return (
    <Text mt={1} fontSize="sm" color="neutral.600" sx={NUM} title={COPY.SPEND_PREVIOUS_TIP(formatInrFull(stats.previousTotal))}>
      {direction !== 0 ? (
        <>
          <Text as="span" aria-hidden mr={1} color="neutral.800" fontWeight="semibold">
            {direction > 0 ? "↑" : "↓"}
          </Text>
          <Text as="span" sx={visuallyHiddenStyle}>
            {direction > 0 ? COPY.SPEND_UP : COPY.SPEND_DOWN}{" "}
          </Text>
        </>
      ) : null}
      <Text as="span" fontWeight="semibold" color="neutral.800">
        {formatPct(Math.abs(stats.changePct))}
      </Text>
      {" · "}
      {COPY.SPEND_PREV(formatInr(stats.previousTotal))}
    </Text>
  );
};

const SpendFigure: React.FC<{ label: string; value: string; title?: string; note?: string; noteTitle?: string }> = ({
  label,
  value,
  title,
  note,
  noteTitle,
}) => (
  <Box>
    <Text fontSize="sm" color="neutral.600">
      {label}
    </Text>
    <Text mt={0.5} fontSize="lg" fontWeight="semibold" color="neutral.900" sx={NUM}>
      <Text as="span" title={title}>
        {value}
      </Text>
      {note ? (
        <Text as="span" ml={2} fontSize="sm" fontWeight="normal" color="neutral.500" title={noteTitle}>
          {note}
        </Text>
      ) : null}
    </Text>
  </Box>
);

/**
 * Spend in the period. Figures on the left: the total and its change against
 * the previous period, then the average per day and the highest day. The chart
 * on the right: spend by hour, day or week. Stacks on narrow screens.
 */
const SpendingActivityCard: React.FC<SpendingActivityCardProps> = ({ stats, isLoading, copy }) => {
  if (isLoading || !stats) {
    return (
      <BudgetSection id="budget-spend" title={COPY.SPEND_TITLE}>
        <Skeleton h="220px" mt={4} borderRadius="md" />
      </BudgetSection>
    );
  }

  const hasSpend = stats.total > 0;
  const { granularity, highest } = stats;

  return (
    <BudgetSection id="budget-spend" title={COPY.SPEND_TITLE}>
      <Flex mt={4} gap={{ base: 6, lg: 10 }} direction={{ base: "column", lg: "row" }}>
        <Box w={{ base: "full", ...FIGURES_WIDTH }} flexShrink={0}>
          <Text fontSize="sm" color="neutral.600">
            {COPY.SPEND_TOTAL}
          </Text>
          <Amount value={stats.total} fontSize="4xl" fontWeight="bold" color="neutral.900" lineHeight="1.2" />
          <SpendChange stats={stats} />

          <Box borderTopWidth="1px" borderColor="neutral.100" my={5} />

          <Stack spacing={4}>
            <SpendFigure label={COPY.SPEND_AVERAGE} value={formatInr(stats.average)} title={formatInrFull(stats.average)} />
            {highest ? (
              <SpendFigure
                label={COPY.SPEND_HIGHEST}
                value={formatInr(highest.spend)}
                title={formatInrFull(highest.spend)}
                note={COPY.SPEND_HIGHEST_ON(formatBucketTick(highest.start, "day"))}
                noteTitle={formatBucketRange(highest, "day")}
              />
            ) : null}
          </Stack>
        </Box>

        {/* With spend but without the API's spend activity: figures only, no chart. */}
        {hasSpend && stats.buckets.length > 0 ? (
          <Box flex="1" minW={0}>
            <SpendActivityChart
              buckets={stats.buckets}
              granularity={granularity}
              linesTotal={stats.linesTotal}
              lineMany={copy.lineMany}
            />
          </Box>
        ) : null}
        {hasSpend ? null : (
          <Flex flex="1" minH="120px" align="center" justify="center" borderRadius="md" bg="neutral.50">
            <Text fontSize="sm" color="neutral.500">
              {COPY.SPEND_EMPTY}
            </Text>
          </Flex>
        )}
      </Flex>
    </BudgetSection>
  );
};

export default SpendingActivityCard;
