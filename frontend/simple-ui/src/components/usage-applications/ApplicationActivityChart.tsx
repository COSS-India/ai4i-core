import { Box, Skeleton, Text } from "@chakra-ui/react";
import React, { useMemo } from "react";
import { Bar, BarChart, CartesianGrid, Cell, Tooltip, XAxis, YAxis } from "recharts";
import { USAGE_APPLICATIONS } from "../../config/usageApplicationsConstants";
import { useMeteringChartColors } from "../../hooks/useMeteringChartColors";
import type { OverviewResponse } from "../../types/metering";
import { formatMeteringYTick } from "../../utils/meteringFormatters";
import {
  buildActivityChartData,
  resolveGraphStep,
  type ActivityChartPoint,
} from "../../utils/usageApplicationsModel";
import MeteringChartPanel, { MeteringEmptyState } from "../metering/MeteringChartPanel";
import MeteringSectionCard from "../metering/MeteringSectionCard";

const { COPY, COLORS } = USAGE_APPLICATIONS;
const CHART_HEIGHT = 260;

const ActivityTooltip: React.FC<{ active?: boolean; payload?: ReadonlyArray<{ payload: ActivityChartPoint }> }> = ({
  active,
  payload,
}) => {
  if (!active || !payload?.length) return null;
  const p = payload[0].payload;
  return (
    <Box bg="surface" border="1px solid" borderColor="neutral.200" borderRadius="lg" px={3} py={2.5} shadow="md" fontSize="sm" minW="200px">
      <Text fontWeight="semibold" color="neutral.800" mb={1.5}>
        {p.title}
        {p.partial ? ` (${COPY.PARTIAL})` : ""}
      </Text>
      <Text color="neutral.700">
        {COPY.ACTIVITY_TIP_COUNT}:{" "}
        <Text as="span" fontWeight="semibold" sx={{ fontVariantNumeric: "tabular-nums" }}>
          {p.value.toLocaleString("en-IN")}
        </Text>
      </Text>
    </Box>
  );
};

interface ApplicationActivityChartProps {
  overview: OverviewResponse | null;
  isLoading: boolean;
  error: string | null;
}

/**
 * Applications with Requests: applications with at least one request per bar
 * (hourly for one day, daily up to 31 days, weekly beyond). A bar that covers
 * only part of its step is drawn lighter.
 */
const ApplicationActivityChart: React.FC<ApplicationActivityChartProps> = ({ overview, isLoading, error }) => {
  const colors = useMeteringChartColors();
  const graph = overview?.application_activity ?? null;
  const period = overview?.scope.period ?? null;
  const step = resolveGraphStep(graph, period);
  const data = useMemo(() => buildActivityChartData(graph, "applications", period), [graph, period]);
  const isEmpty = data.every((p) => p.value === 0);
  const hasPartial = data.some((p) => p.partial && p.value > 0);

  let body: React.ReactNode;
  if (isLoading && !overview) {
    body = <Skeleton h={`${CHART_HEIGHT}px`} borderRadius="md" />;
  } else if (error && !overview) {
    body = <MeteringEmptyState height={CHART_HEIGHT} message={error} />;
  } else if (isEmpty) {
    body = <MeteringEmptyState height={CHART_HEIGHT} message={COPY.ACTIVITY_EMPTY} />;
  } else {
    body = (
      <>
        <MeteringChartPanel height={CHART_HEIGHT}>
          {(size) => (
            <BarChart width={size.width} height={size.height} data={data} margin={{ top: 8, right: 16, left: 4, bottom: 8 }} barCategoryGap="20%">
              <CartesianGrid strokeDasharray="3 3" stroke={colors.grid} vertical={false} />
              <XAxis dataKey="label" stroke={colors.axis} tickLine={false} axisLine={{ stroke: colors.axis }} minTickGap={8} tick={{ fontSize: 11, fill: colors.axis }} />
              <YAxis
                allowDecimals={false}
                tick={{ fontSize: 11, fill: colors.axis }}
                stroke={colors.axis}
                tickFormatter={formatMeteringYTick}
                label={{ value: COPY.ACTIVITY_Y_AXIS, angle: -90, position: "insideLeft", style: { fontSize: 10, fill: colors.axis, fontWeight: 600 } }}
              />
              <Tooltip cursor={{ fill: "rgba(148, 163, 184, 0.15)" }} content={<ActivityTooltip />} />
              <Bar dataKey="value" fill={COLORS.ACTIVITY_BAR} radius={[4, 4, 0, 0]} maxBarSize={48}>
                {data.map((p) => (
                  <Cell key={p.ts} fill={COLORS.ACTIVITY_BAR} fillOpacity={p.partial ? 0.5 : 1} />
                ))}
              </Bar>
            </BarChart>
          )}
        </MeteringChartPanel>
        {hasPartial ? (
          <Text mt={2} fontSize="xs" color="neutral.500">
            {COPY.PARTIAL_NOTE}
          </Text>
        ) : null}
      </>
    );
  }

  return (
    <MeteringSectionCard title={COPY.ACTIVITY_TITLE} subtitle={COPY.ACTIVITY_SUBTITLE(COPY.STEP_UNIT[step])}>
      {body}
    </MeteringSectionCard>
  );
};

export default ApplicationActivityChart;
