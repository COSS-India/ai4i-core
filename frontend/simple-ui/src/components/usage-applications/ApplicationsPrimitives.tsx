import { Badge, Box, Flex, Text, VisuallyHidden } from "@chakra-ui/react";
import React from "react";
import { USAGE_APPLICATIONS } from "../../config/usageApplicationsConstants";
import type { CountPercent } from "../../types/applicationUsage";
import { formatCount, formatPct } from "../../utils/usageBudgetFormat";
import { NUM } from "../usage-budget/BudgetPrimitives";

const { COPY, COLORS } = USAGE_APPLICATIONS;

/**
 * A single right-aligned "—" for a count cell when there were no requests in the period.
 * Screen readers hear "No requests in this period" instead of the dash.
 */
export const NoRequestsDash: React.FC = () => (
  <Text fontSize="sm" color="gray.500" textAlign="right">
    <span aria-hidden="true">—</span>
    <VisuallyHidden>{COPY.NO_REQUESTS}</VisuallyHidden>
  </Text>
);

/**
 * A count with its share under it, right-aligned: "1,234" / "12.5% of total".
 * Without requests, a single "—".
 */
export const CountShareCell: React.FC<{ count: number; percentage: number | null; suffix: string }> = ({
  count,
  percentage,
  suffix,
}) => {
  if (count === 0) return <NoRequestsDash />;
  return (
    <Box textAlign="right" sx={NUM}>
      <Text fontSize="sm" fontWeight="semibold" color="gray.800">
        {formatCount(count)}
      </Text>
      <Text fontSize="xs" color="gray.500">
        {percentage == null ? "—" : `${formatPct(percentage)} ${suffix}`}
      </Text>
    </Box>
  );
};

/**
 * Successful and failed counts over a green/red bar, with their % under it.
 * Without requests, `emptyText` instead.
 */
export const RequestHealthCell: React.FC<{
  successful: CountPercent;
  failed: CountPercent;
  emptyText?: string;
}> = ({ successful, failed, emptyText = COPY.NO_REQUESTS }) => {
  const total = successful.count + failed.count;
  if (total === 0) {
    return (
      <Text fontSize="xs" color="gray.500">
        {emptyText}
      </Text>
    );
  }
  const okWidth = (successful.count / total) * 100;
  return (
    <Box minW="200px" sx={NUM}>
      <Flex justify="space-between" gap={3} fontSize="xs" fontWeight="semibold">
        <Text as="span" color={COLORS.SUCCESS}>
          {formatCount(successful.count)}
        </Text>
        <Text as="span" color={COLORS.FAILED}>
          {formatCount(failed.count)}
        </Text>
      </Flex>
      <Box
        h="6px"
        my={1.5}
        borderRadius="full"
        overflow="hidden"
        bg={COLORS.HEALTH_FAILED}
        role="img"
        aria-label={`${formatCount(successful.count)} ${COPY.SUCCESSFUL}, ${formatCount(failed.count)} ${COPY.FAILED}`}
      >
        <Box h="full" w={`${okWidth}%`} bg={COLORS.HEALTH_SUCCESS} />
      </Box>
      <Flex justify="space-between" gap={3} fontSize="xs" color="gray.500">
        <Text as="span">
          {formatPct(successful.percentage)} {COPY.SUCCESSFUL}
        </Text>
        <Text as="span">
          {formatPct(failed.percentage)} {COPY.FAILED}
        </Text>
      </Flex>
    </Box>
  );
};

/** A small tag after a name, e.g. "Created after period". */
export const RowTag: React.FC<{ label: string }> = ({ label }) => (
  <Badge
    ml={2}
    fontSize="10px"
    fontWeight="medium"
    textTransform="none"
    borderRadius="full"
    px={2}
    color="#9C4221"
    bg="#FEF3E2"
    borderWidth="1px"
    borderColor="#F6D7B5"
  >
    {label}
  </Badge>
);
