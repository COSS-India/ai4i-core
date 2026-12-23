import {
  Box,
  Card,
  CardBody,
  CardHeader,
  Heading,
  HStack,
  Text,
  VStack,
} from "@chakra-ui/react";
import React from "react";
import InfoTip from "../common/InfoTip";

interface MeteringSectionCardProps {
  title: string;
  subtitle?: string;
  action?: React.ReactNode;
  children: React.ReactNode;
  /** Small grey section label (reference design). */
  sectionLabel?: boolean;
  /** Render title block only — no card wrapper. */
  bare?: boolean;
}

const MeteringSectionCard: React.FC<MeteringSectionCardProps> = ({
  title,
  subtitle,
  action,
  children,
  sectionLabel = false,
  bare = false,
}) => {
  const titleBlock = (
    <HStack justify="space-between" align="flex-start" flexWrap="wrap" gap={2} mb={sectionLabel || bare ? 3 : 0}>
      <VStack align="flex-start" spacing={0}>
        {sectionLabel ? (
          <Text fontSize="sm" fontWeight="semibold" color="gray.600">
            {title}
          </Text>
        ) : (
          <Heading size="sm" color="gray.800">
            {title}
          </Heading>
        )}
        {subtitle ? (
          <Text fontSize="xs" color="gray.500" mt={0.5}>
            {subtitle}
          </Text>
        ) : null}
      </VStack>
      {action}
    </HStack>
  );

  if (bare) {
    return (
      <Box>
        {titleBlock}
        {children}
      </Box>
    );
  }

  return (
    <Card variant="outline" borderColor="gray.200" bg="white" shadow="sm">
      <CardHeader pb={subtitle ? 1 : 3}>{titleBlock}</CardHeader>
      <CardBody pt={subtitle ? 2 : 0}>{children}</CardBody>
    </Card>
  );
};

export default MeteringSectionCard;

/** Arrow for a change against the previous period. */
function trendArrow(pctChange: number): string {
  if (pctChange > 0) return "↑";
  if (pctChange < 0) return "↓";
  return "→";
}

interface KpiCardProps {
  label: string;
  value: React.ReactNode;
  pctChange?: number | null;
  /** Sub-text under the value; a node when part of it needs its own hover tip. */
  helper?: React.ReactNode;
  valueColor?: string;
  /** Override the default size (3xl; 2xl in a panel) — e.g. smaller for long string values. */
  valueFontSize?: string;
  invertTrend?: boolean;   // true = an increase is "bad" (red), e.g. Failed
  /** Hover explanation for computed / non-obvious metrics. */
  tooltip?: string;
  /** The previous period's value, e.g. "Prev 1,234", shown after the change. */
  previous?: string | null;
  /**
   * "panel": one of several KPIs inside a shared card — a one-line label,
   * a smaller value, the helper right under the value, then "↑ 12.5%  Prev 1,234".
   */
  variant?: "card" | "panel";
}

/** Trend colour: green for a good change, red for a bad one, grey for none. */
function trendColor(pctChange: number | null | undefined, invertTrend: boolean): string {
  if (pctChange == null || pctChange === 0) return "gray.500";
  return (pctChange > 0) === invertTrend ? "red.500" : "green.500";
}

/**
 * A KPI's label with its info icon. A card's label takes at least two lines,
 * so values line up across a row when one wraps; a panel's KPIs sit in one card
 * with room for one line. Never clamped: a longer label pushes the value down
 * rather than hiding text or the icon. The icon sits right after the last word
 * and wraps with it, so it never wraps alone.
 */
const KpiLabel: React.FC<{ label: string; tooltip?: string; isPanel: boolean }> = ({ label, tooltip, isPanel }) => {
  const lastSpace = label.lastIndexOf(" ");
  return (
    <Text fontSize="sm" fontWeight="semibold" color="gray.600" lineHeight="1.25" minH={isPanel ? undefined : "2.5em"}>
      {label.slice(0, lastSpace + 1)}
      <Box as="span" whiteSpace="nowrap">
        {label.slice(lastSpace + 1)}
        {tooltip ? (
          <Box as="span" display="inline-flex" ml={1.5} verticalAlign="-1px">
            <InfoTip message={tooltip} />
          </Box>
        ) : null}
      </Box>
    </Text>
  );
};

/**
 * "↑ 12.5% vs previous  Prev 1,234" — in a panel with a previous value, just
 * "↑ 12.5%  Prev 1,234". Without a change, only the previous value, if any.
 */
const KpiTrend: React.FC<{
  pctChange?: number | null;
  previous?: string | null;
  invertTrend: boolean;
  isPanel: boolean;
}> = ({ pctChange, previous, invertTrend, isPanel }) => {
  if (pctChange == null) {
    return previous ? (
      <Text fontSize="sm" color="gray.500">
        {previous}
      </Text>
    ) : null;
  }
  const suffix = isPanel && previous ? "" : " vs previous";
  return (
    <Text fontSize="sm" fontWeight="medium" color={trendColor(pctChange, invertTrend)}>
      {trendArrow(pctChange)} {Math.abs(pctChange).toFixed(1)}%{suffix}
      {previous ? (
        <Text as="span" fontWeight="normal" color="gray.500" ml={2}>
          {previous}
        </Text>
      ) : null}
    </Text>
  );
};

/** A KPI's label, value, trend and helper, without a card around it. */
export const KpiMetric: React.FC<KpiCardProps> = ({
  label,
  value,
  pctChange,
  helper,
  valueColor = "gray.800",
  valueFontSize,
  invertTrend = false,
  tooltip,
  previous,
  variant = "card",
}) => {
  const isPanel = variant === "panel";
  const helperLine = helper ? (
    <Text fontSize="xs" color="gray.500" lineHeight="short">
      {helper}
    </Text>
  ) : null;
  const defaultValueSize = isPanel ? "2xl" : "3xl";

  // A panel puts the helper right under the value; a card puts it last.
  return (
    <VStack align="stretch" spacing={isPanel ? 2 : 3}>
      <KpiLabel label={label} tooltip={tooltip} isPanel={isPanel} />
      <Text as="div" fontSize={valueFontSize ?? defaultValueSize} fontWeight="bold" color={valueColor} lineHeight="1.1" minW={0}>
        {value ?? "—"}
      </Text>
      {isPanel ? helperLine : null}
      <KpiTrend pctChange={pctChange} previous={previous} invertTrend={invertTrend} isPanel={isPanel} />
      {isPanel ? null : helperLine}
    </VStack>
  );
};

export const KpiCard: React.FC<KpiCardProps> = (props) => (
  <Card variant="outline" borderColor="gray.200" bg="white" shadow="sm" borderRadius="lg" h="full">
    <CardBody py={5} px={5}>
      <KpiMetric {...props} />
    </CardBody>
  </Card>
);
