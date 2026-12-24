import { Box, Divider, Flex, Grid, Skeleton, Text } from "@chakra-ui/react";
import React from "react";
import { USAGE_BUDGET } from "../../config/usageBudgetConstants";
import type { BudgetLevel, BudgetSubject } from "../../types/usageBudget";
import { formatCount, formatInr, formatPct } from "../../utils/usageBudgetFormat";
import type { BudgetUtilisation } from "../../utils/usageBudgetModel";
import { Amount, BudgetSection, NUM, StatusMarker } from "./BudgetPrimitives";

const { COLORS, COPY } = USAGE_BUDGET;

interface BudgetOverviewCardProps {
  level: BudgetLevel;
  subject: BudgetSubject | undefined;
  utilisation: BudgetUtilisation | null;
  /** Institutions in scope (platform level caption). */
  lineCount: number;
  isLoading: boolean;
}

const Legend: React.FC<{ color: string; label: string; justify?: "flex-start" | "flex-end" }> = ({
  color,
  label,
  justify = "flex-start",
}) => (
  <Flex align="center" gap={2} justify={justify} fontSize="sm" color="neutral.600">
    <Box w="10px" h="10px" borderRadius="2px" bg={color} aria-hidden />
    <Text as="span">{label}</Text>
  </Flex>
);

/**
 * One bar, % used and % remaining always adding up to 100. The platform card
 * is the total across institutions (no status); the others carry their status
 * and colour the bar by it.
 */
const BudgetOverviewCard: React.FC<BudgetOverviewCardProps> = ({ level, subject, utilisation: u, lineCount, isLoading }) => {
  const isPlatform = level === "platform";
  const caption = isPlatform ? COPY.ACROSS_ALL(formatCount(lineCount)) : subject?.name;

  if (isLoading || !subject || !u) {
    return (
      <BudgetSection id="budget-overview" title={COPY.OVERVIEW_TITLE} titleTip={COPY.OVERVIEW_TIP}>
        <Skeleton h="110px" mt={5} borderRadius="md" />
      </BudgetSection>
    );
  }

  const hasBudget = u.usedPct != null;
  const usedColor = isPlatform ? COLORS.SPENT : COLORS.STATUS[u.status];
  const barLabel = hasBudget
    ? `${formatPct(u.usedPct)} ${COPY.USED_SUFFIX}, ${formatPct(u.remainingPct)} ${COPY.REMAINING_SUFFIX}`
    : COPY.NO_BUDGET_NOTE(subject.name);

  return (
    <BudgetSection id="budget-overview" title={COPY.OVERVIEW_TITLE} titleTip={COPY.OVERVIEW_TIP} caption={caption}>
      <Grid templateColumns={{ base: "1fr", md: "minmax(180px, 0.8fr) auto 2fr" }} gap={{ base: 4, md: 8 }} mt={5} alignItems="center">
        <Box>
          <Text fontSize="sm" color="neutral.600">
            {isPlatform ? COPY.TOTAL_ALLOCATED : COPY.ALLOCATED}
          </Text>
          <Amount value={u.allocated} display="block" fontSize={{ base: "3xl", md: "4xl" }} fontWeight="bold" color="neutral.900" lineHeight="1.2" mt={1} />
          {isPlatform ? null : (
            <Box mt={2}>
              <StatusMarker status={u.status} />
            </Box>
          )}
        </Box>

        <Divider orientation="vertical" display={{ base: "none", md: "block" }} h="full" minH="96px" borderColor="neutral.200" />

        <Box minW={0}>
          <Flex justify="space-between" gap={4}>
            <Box>
              <Legend color={usedColor} label={COPY.SPENT_TO_DATE} />
              <Amount value={u.spent} display="block" fontSize="2xl" fontWeight="bold" color="neutral.900" mt={1} />
            </Box>
            <Box textAlign="right">
              <Legend color={COLORS.REMAINING} label={COPY.REMAINING} justify="flex-end" />
              <Amount value={u.remaining} display="block" fontSize="2xl" fontWeight="bold" color="neutral.900" mt={1} />
              {u.overspent > 0 ? (
                <Text fontSize="xs" color={COLORS.STATUS_TEXT.exhausted} _dark={{ color: COLORS.STATUS_TEXT_DARK.exhausted }} sx={NUM}>
                  {COPY.OVERSPENT_BY} {formatInr(u.overspent)}
                </Text>
              ) : null}
            </Box>
          </Flex>

          <Flex h="20px" mt={3} gap="2px" bg={COLORS.TRACK} _dark={{ bg: COLORS.TRACK_DARK }} borderRadius="full" overflow="hidden" role="img" aria-label={barLabel}>
            {hasBudget ? (
              <>
                {u.usedPct ? <Box w={`${u.usedPct}%`} bg={usedColor} /> : null}
                {u.remainingPct ? <Box w={`${u.remainingPct}%`} bg={COLORS.REMAINING} /> : null}
              </>
            ) : null}
          </Flex>

          <Flex justify="space-between" mt={2} fontSize="sm" color="neutral.700" sx={NUM}>
            {hasBudget ? (
              <>
                <Text as="span">
                  {formatPct(u.usedPct)} {COPY.USED_SUFFIX}
                </Text>
                <Text as="span">
                  {formatPct(u.remainingPct)} {COPY.REMAINING_SUFFIX}
                </Text>
              </>
            ) : (
              <Text as="span" color="neutral.500">
                {COPY.NO_BUDGET_NOTE(subject.name)}
              </Text>
            )}
          </Flex>
        </Box>
      </Grid>
    </BudgetSection>
  );
};

export default BudgetOverviewCard;
