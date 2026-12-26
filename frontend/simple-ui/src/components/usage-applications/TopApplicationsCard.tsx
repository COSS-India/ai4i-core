import { Box, Button, ButtonGroup, Grid, Skeleton, Stack, Text } from "@chakra-ui/react";
import React from "react";
import { USAGE_APPLICATIONS } from "../../config/usageApplicationsConstants";
import type { ApplicationUsageListItem } from "../../types/applicationUsage";
import { formatCount, formatPct } from "../../utils/usageBudgetFormat";
import { MeteringEmptyState } from "../metering/MeteringChartPanel";
import MeteringSectionCard from "../metering/MeteringSectionCard";
import { NUM } from "../usage-budget/BudgetPrimitives";

const { COPY, COLORS, TOP_N_OPTIONS } = USAGE_APPLICATIONS;

type TopN = (typeof TOP_N_OPTIONS)[number];

interface TopApplicationsCardProps {
  rows: ApplicationUsageListItem[];
  isLoading: boolean;
  error: string | null;
  topN: TopN;
  onTopNChange: (n: TopN) => void;
  /** All Institutions: each row names its institution. */
  showInstitution: boolean;
  onOpen: (row: ApplicationUsageListItem) => void;
}

/**
 * Top 5 / Top 10 applications by requests in the period, each with its share
 * of the requests in scope (the institution's, or every institution's).
 */
const TopApplicationsCard: React.FC<TopApplicationsCardProps> = ({
  rows,
  isLoading,
  error,
  topN,
  onTopNChange,
  showInstitution,
  onOpen,
}) => {
  const action = (
    <ButtonGroup size="xs" isAttached variant="outline" role="group" aria-label={COPY.TOP_TOGGLE_LABEL}>
      {TOP_N_OPTIONS.map((n) => (
        <Button
          key={n}
          onClick={() => onTopNChange(n)}
          aria-pressed={topN === n}
          colorScheme={topN === n ? "blue" : "gray"}
          variant={topN === n ? "solid" : "outline"}
        >
          {COPY.TOP_OPTION(n)}
        </Button>
      ))}
    </ButtonGroup>
  );

  let body: React.ReactNode;
  if (isLoading && rows.length === 0) {
    body = <Skeleton h="220px" borderRadius="md" />;
  } else if (error && rows.length === 0) {
    body = <MeteringEmptyState height={220} message={error} />;
  } else if (rows.length === 0) {
    body = <MeteringEmptyState height={220} message={COPY.TOP_EMPTY} />;
  } else {
    // Bars are relative to the busiest application, so the ranking reads at a glance.
    const max = Math.max(...rows.map((r) => r.requests.count), 1);
    body = (
      <Stack as="ol" spacing={3} listStyleType="none" m={0}>
        {rows.map((row) => (
          <Grid
            as="li"
            key={`${row.tenantId}-${row.applicationId}`}
            templateColumns="minmax(120px, 1.2fr) minmax(0, 1fr) 72px 56px"
            gap={3}
            alignItems="center"
            fontSize="sm"
          >
            <Box minW={0}>
              <Button
                variant="link"
                size="sm"
                colorScheme="blue"
                fontWeight="semibold"
                maxW="full"
                justifyContent="flex-start"
                onClick={() => onOpen(row)}
                title={row.name}
              >
                <Text as="span" noOfLines={1}>
                  {row.name}
                </Text>
              </Button>
              {showInstitution && row.institutionName ? (
                <Text fontSize="xs" color="neutral.500" noOfLines={1}>
                  {row.institutionName}
                </Text>
              ) : null}
            </Box>
            <Box h="10px" bg={COLORS.TRACK} _dark={{ bg: COLORS.TRACK_DARK }} borderRadius="sm" overflow="hidden" aria-hidden>
              <Box h="full" w={`${(row.requests.count / max) * 100}%`} bg={COLORS.TOP_BAR} borderRadius="sm" />
            </Box>
            <Text textAlign="right" fontWeight="semibold" color="neutral.800" sx={NUM}>
              {formatCount(row.requests.count)}
            </Text>
            <Text textAlign="right" color="neutral.500" sx={NUM}>
              {formatPct(row.requests.percentage)}
            </Text>
          </Grid>
        ))}
      </Stack>
    );
  }

  return (
    <MeteringSectionCard title={COPY.TOP_TITLE} action={action}>
      {body}
    </MeteringSectionCard>
  );
};

export default TopApplicationsCard;
