import { ChevronDownIcon, ChevronUpIcon } from "@chakra-ui/icons";
import { Box, Collapse, Flex, Grid, Text, Tooltip, chakra, useDisclosure } from "@chakra-ui/react";
import React from "react";
import { USAGE_OVERVIEW } from "../../config/usageOverviewConstants";
import type { RequestsServed, ServedSplit } from "../../types/usageOverview";
import { formatPercent } from "../../utils/meteringFormatters";
import { formatCount } from "../../utils/usageBudgetFormat";
import { shareOf } from "../../utils/usageOverview";
import { NUM } from "../usage-budget/BudgetPrimitives";

const { SERVED, COLORS } = USAGE_OVERVIEW;
const BODY_ID = "usage-overview-served-body";

interface Segment {
  label: string;
  count: number;
  color: string;
}

function segments(served: RequestsServed): Segment[] {
  return [
    { label: SERVED.SEGMENTS.SUCCESSFUL_PRIMARY, count: served.successful.primary, color: COLORS.SUCCESSFUL_PRIMARY },
    { label: SERVED.SEGMENTS.SUCCESSFUL_FALLBACK, count: served.successful.afterFallback, color: COLORS.SUCCESSFUL_FALLBACK },
    { label: SERVED.SEGMENTS.FAILED_FALLBACK, count: served.failed.afterFallback, color: COLORS.FAILED_FALLBACK },
    { label: SERVED.SEGMENTS.FAILED_PRIMARY, count: served.failed.primary, color: COLORS.FAILED_PRIMARY },
  ];
}

/** A count with its share of the row: "1,234 · 97.4%". */
const ServedCell: React.FC<{ count: number; total: number; color: string }> = ({ count, total, color }) => {
  const pct = shareOf(count, total);
  return (
    <Flex align="center" gap={2} justify="flex-end" sx={NUM}>
      <Box w="8px" h="8px" borderRadius="2px" bg={color} flexShrink={0} aria-hidden="true" />
      <Text fontSize="sm" color="gray.600">
        <chakra.span fontWeight="semibold" color="gray.800">
          {formatCount(count)}
        </chakra.span>{" "}
        · {pct == null ? "—" : formatPercent(pct)}
      </Text>
    </Flex>
  );
};

const ServedOutcomeRow: React.FC<{
  label: string;
  split: ServedSplit;
  totalColor: string;
  primaryColor: string;
  fallbackColor: string;
}> = ({ label, split, totalColor, primaryColor, fallbackColor }) => (
  <>
    <Text fontSize="sm" color="gray.700" sx={NUM}>
      {label}{" "}
      <chakra.span fontWeight="bold" color={totalColor}>
        {formatCount(split.total)}
      </chakra.span>
    </Text>
    <ServedCell count={split.primary} total={split.total} color={primaryColor} />
    <ServedCell count={split.afterFallback} total={split.total} color={fallbackColor} />
  </>
);

/**
 * Collapsed: a bar of how requests were served. Expanded: Successful and
 * Failed, each split into Primary model and After fallback. Each row adds up
 * to its KPI; the After fallback column adds up to Fallback Requests.
 */
const RequestsServedRow: React.FC<{ served: RequestsServed }> = ({ served }) => {
  const { isOpen, onToggle } = useDisclosure();
  const total = served.successful.total + served.failed.total;
  const parts = segments(served);
  const barLabel = parts.map((p) => `${p.label} ${formatCount(p.count)}`).join(", ");

  return (
    // A framed box, so it reads as part of Request Outcomes, open or closed.
    <Box border="1px solid" borderColor="gray.200" borderRadius="md" mt={4} overflow="hidden">
      <chakra.button
        type="button"
        onClick={onToggle}
        aria-expanded={isOpen}
        aria-controls={BODY_ID}
        display="flex"
        alignItems="center"
        gap={3}
        w="full"
        px={3}
        py={2.5}
        textAlign="left"
        _hover={{ bg: "gray.50" }}
        _focusVisible={{ boxShadow: "outline" }}
      >
        <Text fontSize="sm" fontWeight="semibold" color="gray.600" whiteSpace="nowrap">
          {SERVED.TITLE}
        </Text>
        <Flex flex={1} h="8px" borderRadius="full" overflow="hidden" bg="gray.100" role="img" aria-label={barLabel}>
          {total > 0
            ? parts
                .filter((p) => p.count > 0)
                .map((p) => (
                  <Tooltip key={p.label} label={`${p.label}: ${formatCount(p.count)}`} hasArrow openDelay={150}>
                    <Box h="full" w={`${(p.count / total) * 100}%`} bg={p.color} />
                  </Tooltip>
                ))
            : null}
        </Flex>
        {isOpen ? <ChevronUpIcon color="gray.500" boxSize={5} /> : <ChevronDownIcon color="gray.500" boxSize={5} />}
      </chakra.button>

      <Collapse in={isOpen} animateOpacity>
        <Box id={BODY_ID} px={3} py={3} borderTop="1px solid" borderColor="gray.100">
          {total === 0 ? (
            <Text fontSize="sm" color="gray.500">
              {SERVED.NO_REQUESTS}
            </Text>
          ) : (
            <Grid templateColumns="minmax(120px, 1fr) 1fr 1fr" columnGap={4} rowGap={2} alignItems="center">
              <Box />
              <Text fontSize="xs" fontWeight="semibold" color="gray.500" textAlign="right" textTransform="uppercase">
                {SERVED.PRIMARY}
              </Text>
              <Text fontSize="xs" fontWeight="semibold" color="gray.500" textAlign="right" textTransform="uppercase">
                {SERVED.AFTER_FALLBACK}
              </Text>
              <ServedOutcomeRow
                label={SERVED.SUCCESSFUL}
                split={served.successful}
                totalColor="green.500"
                primaryColor={COLORS.SUCCESSFUL_PRIMARY}
                fallbackColor={COLORS.SUCCESSFUL_FALLBACK}
              />
              <ServedOutcomeRow
                label={SERVED.FAILED}
                split={served.failed}
                totalColor="red.500"
                primaryColor={COLORS.FAILED_PRIMARY}
                fallbackColor={COLORS.FAILED_FALLBACK}
              />
            </Grid>
          )}
        </Box>
      </Collapse>
    </Box>
  );
};

export default RequestsServedRow;
