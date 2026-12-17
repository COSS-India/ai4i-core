import { Box, Collapse, Flex, Grid, Heading, HStack, Icon, Text, useDisclosure } from "@chakra-ui/react";
import React from "react";
import { FiChevronDown, FiChevronUp } from "react-icons/fi";
import { INSTITUTION_OVERVIEW } from "../../config/institutionOverviewConstants";
import type { InstitutionOverview, OverviewFigure, ServedBreakdown } from "../../types/institutionOverview";
import { figureTrend, formatRps, shareOf } from "../../utils/institutionOverviewModel";
import { formatCount, formatPct } from "../../utils/usageBudgetFormat";
import InfoTip from "../common/InfoTip";
import { NUM } from "../usage-budget/BudgetPrimitives";

const { COPY, COLORS } = INSTITUTION_OVERVIEW;

/** How a rise in a figure reads: good (green), bad (red) or neither (grey). */
type TrendTone = "up-good" | "up-bad" | "neutral";

interface MetricProps {
  label: string;
  tip: string;
  figure: OverviewFigure;
  format?: (n: number) => string;
  /** Line under the value, e.g. "96.2% of total". */
  rate?: string;
  rateColor?: string;
  tone?: TrendTone;
}

function trendColor(direction: number, tone: TrendTone): string {
  if (direction === 0 || tone === "neutral") return "gray.600";
  return (direction > 0) === (tone === "up-good") ? "green.600" : "red.600";
}

const Metric: React.FC<MetricProps> = ({ label, tip, figure, format = formatCount, rate, rateColor = "gray.500", tone = "up-good" }) => {
  const trend = figureTrend(figure, format);
  return (
    <Box minW={0} sx={NUM}>
      <HStack spacing={1.5}>
        <Text fontSize="sm" fontWeight="medium" color="gray.600" noOfLines={1}>
          {label}
        </Text>
        <InfoTip message={tip} />
      </HStack>
      <Text fontSize="3xl" fontWeight="semibold" color="gray.800" lineHeight="40px" mt={1.5}>
        {format(figure.value)}
      </Text>
      <Text fontSize="xs" color={rateColor} minH="18px">
        {rate ?? " "}
      </Text>
      <HStack spacing={2} mt={2} fontSize="xs" whiteSpace="nowrap">
        <Text as="span" fontWeight="medium" color={trendColor(trend.direction, tone)}>
          {trend.text}
        </Text>
        {trend.previous ? (
          <Text as="span" color="gray.500">
            {trend.previous}
          </Text>
        ) : null}
      </HStack>
    </Box>
  );
};

/** A titled white panel whose metrics sit side by side with dividers between them. */
const Panel: React.FC<{ title: string; columns: number; children: React.ReactNode; footer?: React.ReactNode }> = ({
  title,
  columns,
  children,
  footer,
}) => (
  <Flex direction="column" bg="white" borderWidth="1px" borderColor="gray.200" borderRadius="lg" minW={0} aria-label={title} as="section">
    <Heading as="h2" fontSize="md" fontWeight="semibold" color="gray.800" px={5} pt={4}>
      {title}
    </Heading>
    <Grid
      templateColumns={{ base: "1fr", md: `repeat(${columns}, minmax(0, 1fr))` }}
      px={5}
      pt={3}
      pb={5}
      gap={{ base: 4, md: 0 }}
      sx={{
        "& > *": { px: { md: 4 } },
        "& > *:first-of-type": { pl: 0 },
        "& > * + *": { borderLeftWidth: { md: "1px" }, borderColor: "gray.200" },
      }}
    >
      {children}
    </Grid>
    {footer}
  </Flex>
);

/** Collapsible "How requests were served": primary model vs after fallback, for each outcome. */
const ServedBreakdownBox: React.FC<{ served: ServedBreakdown; successful: number; failed: number }> = ({
  served,
  successful,
  failed,
}) => {
  const { isOpen, onToggle } = useDisclosure();
  const total = successful + failed;
  const segments = [
    { n: served.successfulOnPrimary, color: COLORS.SERVED.SUCCESSFUL_PRIMARY, label: COPY.SERVED_SUCCESSFUL_PRIMARY },
    { n: served.successfulAfterFallback, color: COLORS.SERVED.SUCCESSFUL_FALLBACK, label: COPY.SERVED_SUCCESSFUL_FALLBACK },
    { n: served.failedAfterFallback, color: COLORS.SERVED.FAILED_FALLBACK, label: COPY.SERVED_FAILED_FALLBACK },
    { n: served.failedOnPrimary, color: COLORS.SERVED.FAILED_PRIMARY, label: COPY.SERVED_FAILED_PRIMARY },
  ];
  const rows = [
    {
      label: COPY.SUCCESSFUL,
      total: successful,
      color: COLORS.SUCCESS_TEXT,
      cells: [
        { n: served.successfulOnPrimary, color: COLORS.SERVED.SUCCESSFUL_PRIMARY },
        { n: served.successfulAfterFallback, color: COLORS.SERVED.SUCCESSFUL_FALLBACK },
      ],
    },
    {
      label: COPY.FAILED,
      total: failed,
      color: COLORS.FAILED_TEXT,
      cells: [
        { n: served.failedOnPrimary, color: COLORS.SERVED.FAILED_PRIMARY },
        { n: served.failedAfterFallback, color: COLORS.SERVED.FAILED_FALLBACK },
      ],
    },
  ];
  const gridCols = "minmax(0, 1.2fr) minmax(0, 1fr) minmax(0, 1fr)";

  return (
    <Box mx={5} mb={4} borderWidth="1px" borderColor="gray.200" borderRadius="lg">
      <Flex
        as="button"
        type="button"
        w="full"
        align="center"
        gap={3.5}
        px={3.5}
        py={2.5}
        borderRadius="lg"
        _hover={{ bg: "gray.50" }}
        onClick={onToggle}
        aria-expanded={isOpen}
      >
        <Text fontSize="sm" fontWeight="semibold" color="gray.800" whiteSpace="nowrap">
          {COPY.SERVED_TITLE}
        </Text>
        <Flex
          flex={1}
          minW="60px"
          h="6px"
          borderRadius="full"
          overflow="hidden"
          bg="gray.200"
          role="img"
          aria-label={segments.map((s) => `${s.label} ${formatCount(s.n)}`).join(", ")}
        >
          {total > 0
            ? segments.map((s) => (
                <Box key={s.label} h="full" w={`${(s.n / total) * 100}%`} bg={s.color} title={`${s.label}: ${formatCount(s.n)}`} />
              ))
            : null}
        </Flex>
        <Icon as={isOpen ? FiChevronUp : FiChevronDown} color="gray.500" boxSize={4} />
      </Flex>
      <Collapse in={isOpen} animateOpacity>
        <Box borderTopWidth="1px" borderColor="gray.200" px={3.5} pt={2.5} pb={3} sx={NUM} role="table" aria-label={COPY.SERVED_TITLE}>
          <Grid templateColumns={gridCols} gap={3} fontSize="xs" color="gray.500" pb={1} role="row">
            <Box role="columnheader" />
            <Text role="columnheader" textAlign="right">
              {COPY.SERVED_PRIMARY}
            </Text>
            <Text role="columnheader" textAlign="right">
              {COPY.SERVED_FALLBACK}
            </Text>
          </Grid>
          {rows.map((row) => (
            <Grid key={row.label} templateColumns={gridCols} gap={3} alignItems="center" fontSize="sm" color="gray.600" py={1.5} role="row">
              <Text role="rowheader" color="gray.800">
                {row.label}{" "}
                <Text as="span" fontWeight="semibold" color={row.color}>
                  {formatCount(row.total)}
                </Text>
              </Text>
              {row.cells.map((cell, i) => (
                <HStack key={i} role="cell" justify="flex-end" spacing={1.5} whiteSpace="nowrap">
                  <Box w="8px" h="8px" borderRadius="2px" bg={cell.color} flexShrink={0} />
                  <Text as="span" fontWeight="semibold" color="gray.800">
                    {formatCount(cell.n)}
                  </Text>
                  <Text as="span">· {formatPct(shareOf(cell.n, row.total))}</Text>
                </HStack>
              ))}
            </Grid>
          ))}
        </Box>
      </Collapse>
    </Box>
  );
};

/** The KPI band: Request Activity and Request Outcomes panels on a tinted strip. */
const RequestKpiBand: React.FC<{ data: InstitutionOverview }> = ({ data }) => {
  const { total, avgRps, successful, failed, fallback } = data.requests;
  const ofTotal = (n: number) => {
    const pct = shareOf(n, total.value);
    return pct == null ? "—" : COPY.OF_TOTAL(formatPct(pct));
  };

  return (
    <Grid
      templateColumns={{ base: "1fr", xl: "minmax(0, 2fr) minmax(0, 3fr)" }}
      gap={4}
      bg={COLORS.BAND_BG}
      borderWidth="1px"
      borderColor={COLORS.BAND_BORDER}
      borderRadius="xl"
      p={4}
    >
      <Panel title={COPY.REQUEST_ACTIVITY} columns={2}>
        <Metric label={COPY.TOTAL_REQUESTS} tip={COPY.TOTAL_REQUESTS_TIP} figure={total} />
        <Metric label={COPY.AVG_RPS} tip={COPY.AVG_RPS_TIP} figure={avgRps} format={formatRps} />
      </Panel>
      <Panel
        title={COPY.REQUEST_OUTCOMES}
        columns={3}
        footer={<ServedBreakdownBox served={data.served} successful={successful.value} failed={failed.value} />}
      >
        <Metric
          label={COPY.SUCCESSFUL}
          tip={COPY.SUCCESSFUL_TIP}
          figure={successful}
          rate={ofTotal(successful.value)}
          rateColor={total.value ? COLORS.SUCCESS_TEXT : "gray.500"}
        />
        <Metric
          label={COPY.FAILED}
          tip={COPY.FAILED_TIP}
          figure={failed}
          rate={ofTotal(failed.value)}
          rateColor={failed.value ? COLORS.FAILED_TEXT : "gray.500"}
          tone="up-bad"
        />
        <Metric label={COPY.FALLBACK} tip={COPY.FALLBACK_TIP} figure={fallback} rate={ofTotal(fallback.value)} tone="neutral" />
      </Panel>
    </Grid>
  );
};

export default RequestKpiBand;
