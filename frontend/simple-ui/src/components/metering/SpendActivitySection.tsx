import { Box, HStack, SimpleGrid, Text } from "@chakra-ui/react";
import React, { useMemo } from "react";
import { Bar, BarChart, CartesianGrid, Tooltip, XAxis, YAxis } from "recharts";
import { METERING } from "../../config/meteringConstants";
import { useMeteringChartColors } from "../../hooks/useMeteringChartColors";
import type { SpendActivity, SpendGranularity } from "../../types/applicationUsage";
import { USAGE_SPEND_ACCENT, formatSpendMoney, formatSpendMoneyExact } from "../../utils/usageSpendHelpers";
import MeteringAsyncState from "./MeteringAsyncState";
import MeteringChartPanel, { MeteringEmptyState } from "./MeteringChartPanel";
import MeteringSectionCard, { KpiCard } from "./MeteringSectionCard";

const IST = "Asia/Kolkata";
const copy = METERING.APPLICATION_BUDGET;

interface ChartPoint {
  label: string;
  spend: number;
  apiKeysSpending: number;
}

function formatDay(iso: string): string {
  return new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: IST });
}

/** A bucket's label: its hour, its day, or its first and last day. */
function bucketLabel(start: string, end: string, granularity: SpendGranularity): string {
  if (granularity === "hour") {
    return new Date(start).toLocaleTimeString("en-GB", {
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
      timeZone: IST,
    });
  }
  if (granularity === "day") return formatDay(start);
  // `end` is exclusive: the week's last day starts a millisecond before it.
  const lastDay = new Date(new Date(end).getTime() - 1).toISOString();
  return `${formatDay(start)} – ${formatDay(lastDay)}`;
}

const SpendTooltip: React.FC<{
  active?: boolean;
  payload?: ReadonlyArray<{ payload: ChartPoint }>;
  apiKeysTotal: number;
  currency: string;
}> = ({ active, payload, apiKeysTotal, currency }) => {
  if (!active || !payload?.length) return null;
  const p = payload[0].payload;
  return (
    <Box bg="white" border="1px solid" borderColor="gray.200" borderRadius="lg" px={3} py={2.5} shadow="md" fontSize="sm" minW="200px">
      <Text fontWeight="semibold" color="gray.800" mb={1.5}>{p.label}</Text>
      <HStack justify="space-between" spacing={4}>
        <Text color="gray.600">{copy.SPEND}</Text>
        <Text fontWeight="medium">{formatSpendMoneyExact(p.spend, currency)}</Text>
      </HStack>
      <HStack justify="space-between" spacing={4}>
        <Text color="gray.600">{copy.KEYS_SPENDING}</Text>
        <Text fontWeight="medium">{`${p.apiKeysSpending} ${copy.OF} ${apiKeysTotal}`}</Text>
      </HStack>
    </Box>
  );
};

interface SpendActivitySectionProps {
  activity?: SpendActivity;
  isLoading: boolean;
  errorMessage: string | null;
  periodTitle: string;
  currency?: string;
}

const SpendActivitySection: React.FC<SpendActivitySectionProps> = ({
  activity,
  isLoading,
  errorMessage,
  periodTitle,
  currency = "INR",
}) => {
  const colors = useMeteringChartColors();
  const chartData = useMemo<ChartPoint[]>(
    () =>
      activity?.buckets.map((b) => ({
        label: bucketLabel(b.start, b.end, activity.granularity),
        spend: b.spend,
        apiKeysSpending: b.apiKeysSpending,
      })) ?? [],
    [activity],
  );

  return (
    <MeteringSectionCard title={copy.ACTIVITY} subtitle={periodTitle} sectionLabel>
      <MeteringAsyncState isLoading={isLoading} isEmpty={!activity} errorMessage={errorMessage}>
        {activity ? (
          <>
            <SimpleGrid columns={{ base: 1, md: 3 }} spacing={4} mb={5}>
              <KpiCard
                label={copy.TOTAL_SPEND}
                value={formatSpendMoneyExact(activity.total, currency)}
                pctChange={activity.changePct}
                helper={`${copy.PREVIOUS}: ${formatSpendMoneyExact(activity.previousTotal, currency)}`}
                valueFontSize="2xl"
              />
              <KpiCard
                label={copy.AVERAGE_PER_DAY}
                value={formatSpendMoneyExact(activity.averagePerDay, currency)}
                valueFontSize="2xl"
              />
              <KpiCard
                label={copy.HIGHEST_DAY}
                value={activity.highestDay ? formatSpendMoneyExact(activity.highestDay.amount, currency) : "—"}
                helper={activity.highestDay ? formatDay(activity.highestDay.date) : undefined}
                valueFontSize="2xl"
              />
            </SimpleGrid>
            {activity.total === 0 ? (
              <MeteringEmptyState message={copy.NO_ACTIVITY} />
            ) : (
              <MeteringChartPanel height={280}>
                {(size) => (
                  <BarChart width={size.width} height={size.height} data={chartData} margin={{ top: 8, right: 16, left: 4, bottom: 24 }} barCategoryGap="20%">
                    <CartesianGrid strokeDasharray="3 3" stroke={colors.grid} vertical={false} />
                    <XAxis dataKey="label" stroke={colors.axis} tickLine={false} axisLine={{ stroke: colors.axis }} height={40} tick={{ fontSize: 11, fill: colors.axis }} />
                    <YAxis
                      tick={{ fontSize: 11, fill: colors.axis }}
                      stroke={colors.axis}
                      tickFormatter={(v: number) => (v === 0 ? "0" : formatSpendMoney(v, currency))}
                      width={72}
                    />
                    <Tooltip
                      cursor={{ fill: "rgba(148, 163, 184, 0.15)" }}
                      content={<SpendTooltip apiKeysTotal={activity.apiKeysTotal} currency={currency} />}
                    />
                    <Bar dataKey="spend" fill={USAGE_SPEND_ACCENT} radius={[4, 4, 0, 0]} maxBarSize={48} />
                  </BarChart>
                )}
              </MeteringChartPanel>
            )}
          </>
        ) : null}
      </MeteringAsyncState>
    </MeteringSectionCard>
  );
};

export default SpendActivitySection;
