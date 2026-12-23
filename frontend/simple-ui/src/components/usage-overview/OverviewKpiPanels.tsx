import { Box, Card, CardBody, Grid, SimpleGrid, Text } from "@chakra-ui/react";
import React, { useMemo } from "react";
import { METERING } from "../../config/meteringConstants";
import { USAGE_OVERVIEW } from "../../config/usageOverviewConstants";
import type { MeteringCell } from "../../types/metering";
import { formatPercent } from "../../utils/meteringFormatters";
import { formatCount } from "../../utils/usageBudgetFormat";
import { findKpi, formatAvgRps, kpiCount, outcomeShares, splitRequestsServed } from "../../utils/usageOverview";
import { KpiMetric } from "../metering/MeteringSectionCard";
import RequestsServedRow from "./RequestsServedRow";

const KEYS = METERING.KPI.KEYS;
const { KPI, TOOLTIPS, PANELS } = USAGE_OVERVIEW;
const DASH = METERING.GRAPH.EMPTY_VALUE;

interface Metric {
  key: string;
  label: string;
  value: string;
  tooltip: string;
  pctChange?: number | null;
  /** "Prev 1,234": the previous period's value the trend compares against. */
  previous?: string | null;
  helper?: string;
  valueColor?: string;
  invertTrend?: boolean;
}

type Bp<T> = { base: T; sm: T; xl?: T };

/**
 * Spacing and divider for the i-th metric. Side by side from `sm`, a light
 * divider on the left; stacked (base, and from `xl` when `stackOnXl`), on top.
 */
function cellStyle(i: number, stackOnXl: boolean) {
  const first = i === 0;
  const bp = <T,>(base: T, sm: T, xl: T): Bp<T> => (stackOnXl ? { base, sm, xl } : { base, sm });
  return {
    pl: bp(0, first ? 0 : 5, 0),
    pr: bp(0, 5, 0),
    pt: bp(first ? 0 : 3, 0, first ? 0 : 3),
    pb: bp(3, 0, first ? 3 : 0),
    borderLeftWidth: bp("0", first ? "0" : "1px", "0"),
    borderTopWidth: bp(first ? "0" : "1px", "0", first ? "0" : "1px"),
    borderStyle: "solid",
    borderColor: "gray.200",
  };
}

/** A titled card of KPIs with a light divider between them. */
const KpiPanel: React.FC<{
  title: string;
  metrics: Metric[];
  /** Stack the metrics from `xl`, where the card is a narrow column. */
  stackOnXl?: boolean;
  children?: React.ReactNode;
}> = ({ title, metrics, stackOnXl = false, children }) => (
  <Card variant="outline" borderColor="gray.200" bg="white" shadow="sm" borderRadius="lg" as="section" aria-label={title}>
    <CardBody py={4} px={5}>
      <Text fontSize="sm" fontWeight="semibold" color="gray.600" mb={3}>
        {title}
      </Text>
      <SimpleGrid columns={stackOnXl ? { base: 1, sm: metrics.length, xl: 1 } : { base: 1, sm: metrics.length }} spacing={0}>
        {metrics.map((m, i) => (
          <Box key={m.key} {...cellStyle(i, stackOnXl)}>
            <KpiMetric
              label={m.label}
              value={m.value}
              tooltip={m.tooltip}
              pctChange={m.pctChange}
              previous={m.previous}
              helper={m.helper}
              valueColor={m.valueColor}
              invertTrend={m.invertTrend}
              variant="panel"
            />
          </Box>
        ))}
      </SimpleGrid>
      {children}
    </CardBody>
  </Card>
);

/** "Prev 1,234" from the KPI's previous value (compact above 1,000, as the API sends it). */
function previousText(cell: MeteringCell | undefined, format: (v: MeteringCell["value"]) => string = String): string | null {
  if (cell?.previous == null || cell.previous === "") return null;
  return `${KPI.PREV} ${format(cell.previous)}`;
}

/**
 * "Prev <0.01" for Average Requests/sec. The API rounds the previous rate to
 * 4 decimals, so a small one arrives as 0 while its % change, worked out from
 * the unrounded rate, is real: a 0 with a % change was above 0.
 */
function previousRpsText(cell: MeteringCell | undefined): string | null {
  if (cell?.previous == null || cell.previous === "") return null;
  if (Number(cell.previous) === 0 && cell.pct_change != null) return `${KPI.PREV} <0.01`;
  return previousText(cell, formatAvgRps);
}

/** A count KPI's value: exact with grouping when the API sends the count, else as sent. */
function countValue(cell: MeteringCell | undefined): string {
  const n = kpiCount(cell);
  if (n != null && cell?.count != null) return formatCount(n);
  if (cell?.value == null) return DASH;
  return String(cell.value);
}

/**
 * Institution Admin's Overview KPIs: Request Activity (Total Requests, Average
 * Requests/sec) and Request Outcomes (Successful, Failed, Fallback Requests),
 * with how requests were served under the outcomes.
 */
const OverviewKpiPanels: React.FC<{ kpis: MeteringCell[] }> = ({ kpis }) => {
  const { activity, outcomes, served } = useMemo(() => {
    const total = findKpi(kpis, KEYS.TOTAL_REQUESTS);
    const shares = outcomeShares(kpis);
    const rate = (pct: number | null) => (pct == null ? DASH : `${formatPercent(pct)} ${KPI.OF_TOTAL}`);
    const avgRps = findKpi(kpis, KEYS.AVG_RPS);
    const successful = findKpi(kpis, KEYS.SUCCESSFUL);
    const failed = findKpi(kpis, KEYS.FAILED);
    const fallback = findKpi(kpis, KEYS.FALLBACK_REQUESTS);

    const activityMetrics: Metric[] = [
      { key: KEYS.TOTAL_REQUESTS, label: KPI.TOTAL_REQUESTS, value: countValue(total), tooltip: TOOLTIPS.TOTAL_REQUESTS, pctChange: total?.pct_change, previous: previousText(total) },
      { key: KEYS.AVG_RPS, label: KPI.AVG_RPS, value: formatAvgRps(avgRps?.value), tooltip: TOOLTIPS.AVG_RPS, pctChange: avgRps?.pct_change, previous: previousRpsText(avgRps) },
    ];
    const outcomeMetrics: Metric[] = [
      { key: KEYS.SUCCESSFUL, label: KPI.SUCCESSFUL, value: countValue(successful), tooltip: TOOLTIPS.SUCCESSFUL, pctChange: successful?.pct_change, previous: previousText(successful), helper: rate(shares.successful), valueColor: "green.500" },
      { key: KEYS.FAILED, label: KPI.FAILED, value: countValue(failed), tooltip: TOOLTIPS.FAILED, pctChange: failed?.pct_change, previous: previousText(failed), helper: rate(shares.failed), valueColor: "red.500", invertTrend: true },
    ];
    // Only a source that records fallbacks sends this KPI.
    if (fallback) {
      outcomeMetrics.push({
        key: KEYS.FALLBACK_REQUESTS, label: KPI.FALLBACK_REQUESTS, value: countValue(fallback), tooltip: TOOLTIPS.FALLBACK_REQUESTS,
        pctChange: fallback.pct_change, previous: previousText(fallback), helper: rate(shares.fallback), valueColor: "orange.500", invertTrend: true,
      });
    }
    // Hidden unless every count behind the split is exact (see kpiCount).
    return { activity: activityMetrics, outcomes: outcomeMetrics, served: splitRequestsServed(kpis) };
  }, [kpis]);

  return (
    // From xl, Request Activity is a narrow column with its two KPIs stacked,
    // about as tall as Request Outcomes.
    <Grid templateColumns={{ base: "1fr", xl: "minmax(240px, 1fr) 3fr" }} gap={4}>
      <KpiPanel title={PANELS.ACTIVITY} metrics={activity} stackOnXl />
      <KpiPanel title={PANELS.OUTCOMES} metrics={outcomes}>
        {served ? <RequestsServedRow served={served} /> : null}
      </KpiPanel>
    </Grid>
  );
};

export default OverviewKpiPanels;
