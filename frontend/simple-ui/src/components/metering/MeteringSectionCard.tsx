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
          <Text fontSize="sm" fontWeight="semibold" color="neutral.600">
            {title}
          </Text>
        ) : (
          <Heading size="sm" color="neutral.800">
            {title}
          </Heading>
        )}
        {subtitle ? (
          <Text fontSize="xs" color="neutral.500" mt={0.5}>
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
    <Card variant="outline" borderColor="neutral.200" bg="surface" shadow="sm">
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
  /** Override default 3xl — use a smaller size for long string values. */
  valueFontSize?: string;
  invertTrend?: boolean;   // true = an increase is "bad" (red), e.g. Failed
  /** Hover explanation for computed / non-obvious metrics. */
  tooltip?: string;
  /** The previous period's value, e.g. "Prev 1,234", shown after the change. */
  previous?: string | null;
}

export const KpiCard: React.FC<KpiCardProps> = ({
  label,
  value,
  pctChange,
  helper,
  valueColor = "neutral.800",
  valueFontSize = "3xl",
  invertTrend = false,
  tooltip,
  previous,
}) => {
  const trendColor =
    pctChange == null || pctChange === 0
      ? "neutral.500"
      : (pctChange > 0) !== invertTrend
        ? "green.500"
        : "red.500";

  return (
    // The card spans two rows of its parent grid and shares them (subgrid), so every label in a
    // row of cards is as tall as the longest one and the values line up below them.
    <Card
      variant="outline"
      borderColor="neutral.200"
      bg="surface"
      shadow="sm"
      borderRadius="lg"
      display="grid"
      gridRow="span 2"
      gridTemplateRows="subgrid"
      rowGap={3}
      py={5}
      px={5}
    >
      {/* The tip flows after the label's last word instead of taking a column of its own. */}
      <Text fontSize="sm" fontWeight="semibold" color="neutral.600" lineHeight="20px">
        {label}
        {tooltip ? (
          <Box as="span" display="inline-block" h="14px" lineHeight="14px" ml={1.5} verticalAlign="-2px">
            <InfoTip message={tooltip} />
          </Box>
        ) : null}
      </Text>
      <VStack align="stretch" spacing={3}>
        <Text
          as="div"
          fontSize={valueFontSize}
          fontWeight="bold"
          color={valueColor}
          lineHeight="1.1"
          minW={0}
        >
          {value ?? "—"}
        </Text>
        {pctChange == null ? null : (
          <Text fontSize="sm" fontWeight="medium" color={trendColor}>
            {trendArrow(pctChange)}{" "}
            {Math.abs(pctChange).toFixed(1)}% vs previous
            {previous ? (
              <Text as="span" fontWeight="normal" color="neutral.500" ml={2}>
                {previous}
              </Text>
            ) : null}
          </Text>
        )}
        {pctChange == null && previous ? (
          <Text fontSize="sm" color="neutral.500">
            {previous}
          </Text>
        ) : null}
        {helper ? (
          <Text fontSize="xs" color="neutral.500" lineHeight="short">
            {helper}
          </Text>
        ) : null}
      </VStack>
    </Card>
  );
};
