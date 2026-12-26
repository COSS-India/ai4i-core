import { Badge, Box, Flex, Text } from "@chakra-ui/react";
import React from "react";
import { USAGE_APPLICATIONS } from "../../config/usageApplicationsConstants";
import type { CountPercent } from "../../types/applicationUsage";
import { formatCount, formatPct } from "../../utils/usageBudgetFormat";
import { NUM } from "../usage-budget/BudgetPrimitives";

const { COPY, COLORS } = USAGE_APPLICATIONS;

/** A count with its share under it, right-aligned: "1,234" / "12.5% of total". */
export const CountShareCell: React.FC<{ count: number; percentage: number | null; suffix: string }> = ({
  count,
  percentage,
  suffix,
}) => (
  <Box textAlign="right" sx={NUM}>
    <Text fontSize="sm" fontWeight="semibold" color="neutral.800">
      {formatCount(count)}
    </Text>
    <Text fontSize="xs" color="neutral.500">
      {percentage == null || count === 0 ? "—" : `${formatPct(percentage)} ${suffix}`}
    </Text>
  </Box>
);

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
      <Text fontSize="xs" color="neutral.500">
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
      <Flex justify="space-between" gap={3} fontSize="xs" color="neutral.500">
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
    _dark={{ color: "orange.800", bg: "orange.50", borderColor: "orange.100" }}
  >
    {label}
  </Badge>
);
