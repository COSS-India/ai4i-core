import { Box, HStack, Text, visuallyHiddenStyle } from "@chakra-ui/react";
import React from "react";
import { Bar, BarChart, CartesianGrid, Tooltip, XAxis, YAxis } from "recharts";
import { USAGE_BUDGET } from "../../config/usageBudgetConstants";
import { useMeteringChartColors } from "../../hooks/useMeteringChartColors";
import type { SpendBucket, SpendGranularity } from "../../types/usageBudget";
import {
  formatBucketRange,
  formatBucketTick,
  formatCount,
  formatInr,
  formatInrFull,
} from "../../utils/usageBudgetFormat";
import MeteringChartPanel from "../metering/MeteringChartPanel";
import { NUM } from "./BudgetPrimitives";

const { COLORS, COPY } = USAGE_BUDGET;

const CHART_HEIGHT = 220;

interface SpendActivityChartProps {
  buckets: SpendBucket[];
  granularity: SpendGranularity;
  /** Lines in scope, for "N of M"; null when unknown. */
  linesTotal: number | null;
  /** "institutions" / "applications" / "API Keys". */
  lineMany: string;
}

function linesSpendingText(bucket: SpendBucket, linesTotal: number | null, lineMany: string): string {
  return COPY.SPEND_LINES_SPENDING(
    formatCount(bucket.linesSpending),
    linesTotal == null ? null : formatCount(linesTotal),
    lineMany,
  );
}

interface SpendTooltipProps {
  active?: boolean;
  payload?: ReadonlyArray<{ payload: SpendBucket }>;
  granularity: SpendGranularity;
  linesTotal: number | null;
  lineMany: string;
}

/** The value leads; when and how many lines spent follow. */
const SpendTooltip: React.FC<SpendTooltipProps> = ({ active, payload, granularity, linesTotal, lineMany }) => {
  if (!active || !payload?.length) return null;
  const bucket = payload[0].payload;
  return (
    <Box bg="white" border="1px solid" borderColor="gray.200" borderRadius="lg" px={3} py={2.5} shadow="md" fontSize="sm" minW="180px">
      <HStack spacing={2} align="center">
        <Box w="10px" h="2px" bg={COLORS.SPENT} flex="none" aria-hidden />
        <Text fontWeight="semibold" color="gray.900" sx={NUM}>
          {formatInrFull(bucket.spend)}
        </Text>
      </HStack>
      <Text mt={1} color="gray.600">
        {formatBucketRange(bucket, granularity)}
      </Text>
      <Text color="gray.500" fontSize="xs" sx={NUM}>
        {linesSpendingText(bucket, linesTotal, lineMany)}
      </Text>
    </Box>
  );
};

/** Spend per hour, day or week across the period, with the same figures as a table for screen readers. */
const SpendActivityChart: React.FC<SpendActivityChartProps> = ({ buckets, granularity, linesTotal, lineMany }) => {
  const colors = useMeteringChartColors();
  const label = COPY.SPEND_CHART_LABEL(granularity);

  return (
    <Box mt={5}>
      <Box role="img" aria-label={label}>
        <MeteringChartPanel height={CHART_HEIGHT} minWidth={280}>
          {(size) => (
            <BarChart
              width={size.width}
              height={size.height}
              data={buckets}
              margin={{ top: 8, right: 8, left: 0, bottom: 0 }}
              barCategoryGap="20%"
            >
              <CartesianGrid stroke={colors.grid} vertical={false} />
              <XAxis
                dataKey="start"
                tickFormatter={(start: string) => formatBucketTick(start, granularity)}
                tick={{ fontSize: 11, fill: colors.axis }}
                tickLine={false}
                axisLine={{ stroke: colors.grid }}
                interval="preserveStartEnd"
                minTickGap={16}
              />
              <YAxis
                tickFormatter={(value: number) => formatInr(value)}
                tick={{ fontSize: 11, fill: colors.axis }}
                tickLine={false}
                axisLine={false}
                width={64}
              />
              <Tooltip
                cursor={{ fill: "rgba(148, 163, 184, 0.15)" }}
                content={<SpendTooltip granularity={granularity} linesTotal={linesTotal} lineMany={lineMany} />}
              />
              <Bar dataKey="spend" fill={COLORS.SPENT} radius={[4, 4, 0, 0]} maxBarSize={24} isAnimationActive={false} />
            </BarChart>
          )}
        </MeteringChartPanel>
      </Box>
      <Box as="table" sx={visuallyHiddenStyle}>
        <caption>{label}</caption>
        <thead>
          <tr>
            <th scope="col">{COPY.SPEND_COL_WHEN}</th>
            <th scope="col">{COPY.SPEND_COL_SPEND}</th>
            <th scope="col">{COPY.SPEND_COL_LINES}</th>
          </tr>
        </thead>
        <tbody>
          {buckets.map((bucket) => (
            <tr key={bucket.start}>
              <th scope="row">{formatBucketRange(bucket, granularity)}</th>
              <td>{formatInrFull(bucket.spend)}</td>
              <td>{linesSpendingText(bucket, linesTotal, lineMany)}</td>
            </tr>
          ))}
        </tbody>
      </Box>
    </Box>
  );
};

export default SpendActivityChart;
