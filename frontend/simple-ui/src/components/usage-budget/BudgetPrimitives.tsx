import { Badge, Box, Card, CardBody, Flex, HStack, Heading, Text, Tooltip } from "@chakra-ui/react";
import React from "react";
import { USAGE_BUDGET } from "../../config/usageBudgetConstants";
import type { BudgetStatus } from "../../types/usageBudget";
import { apiKeyLifecycle } from "../../utils/usageApplicationsModel";
import { formatInr, formatInrFull, formatPct } from "../../utils/usageBudgetFormat";
import type { BudgetUtilisation } from "../../utils/usageBudgetModel";

const { COLORS, COPY, STATUS_LABELS } = USAGE_BUDGET;

/** Numbers line up in columns. */
export const NUM = { fontVariantNumeric: "tabular-nums" } as const;

// ---------------------------------------------------------------- section card

interface BudgetSectionProps {
  id: string;
  title: string;
  titleTip?: string;
  /** Right-aligned caption, e.g. "6 institutions". */
  caption?: React.ReactNode;
  children: React.ReactNode;
}

export const BudgetSection: React.FC<BudgetSectionProps> = ({ id, title, titleTip, caption, children }) => (
  <Card as="section" aria-labelledby={id} variant="outline" borderColor="gray.200" bg="white" shadow="sm" borderRadius="lg">
    <CardBody px={{ base: 4, md: 6 }} py={5}>
      <Flex justify="space-between" align="baseline" gap={3} wrap="wrap">
        <Tooltip label={titleTip} isDisabled={!titleTip} hasArrow placement="top-start">
          <Heading as="h2" id={id} size="sm" color="gray.800" fontWeight="semibold">
            {title}
          </Heading>
        </Tooltip>
        {caption ? (
          <Text fontSize="sm" color="gray.500" sx={NUM}>
            {caption}
          </Text>
        ) : null}
      </Flex>
      {children}
    </CardBody>
  </Card>
);

// ---------------------------------------------------------------- status marker

/** Shape differs per status, so the status never depends on colour alone. */
const MARKER_SHAPE: Record<BudgetStatus, Record<string, string | number>> = {
  within: { w: "8px", h: "8px", borderRadius: "full" },
  nearing: { w: "10px", h: "9px", clipPath: "polygon(50% 0, 100% 100%, 0 100%)" },
  exhausted: { w: "8px", h: "8px", borderRadius: "1px" },
  none: { w: "8px", h: "2px" },
};

export const StatusMarker: React.FC<{ status: BudgetStatus; fontSize?: string }> = ({ status, fontSize = "sm" }) => (
  <HStack as="span" spacing={1.5} display="inline-flex" color={COLORS.STATUS_TEXT[status]} fontSize={fontSize} fontWeight="medium">
    <Box as="span" flex="none" bg={status === "none" ? "#94A3B8" : COLORS.STATUS[status]} {...MARKER_SHAPE[status]} aria-hidden />
    <Text as="span">{STATUS_LABELS[status]}</Text>
  </HStack>
);

/** "Revoked" or "Expired" beside an API Key's name; nothing for a current key. */
export const ApiKeyLifecycleBadge: React.FC<{ apiKey: { isActive: boolean; isCurrent?: boolean } }> = ({ apiKey }) => {
  const lifecycle = apiKeyLifecycle(apiKey);
  if (lifecycle === "current") return null;
  return (
    <Badge colorScheme="gray" fontSize="10px" textTransform="none" flex="none">
      {COPY.KEY_LIFECYCLE[lifecycle]}
    </Badge>
  );
};

// ---------------------------------------------------------------- money

/** Compact amount with the exact figure on hover. */
export const Amount: React.FC<{ value: number | null | undefined } & React.ComponentProps<typeof Text>> = ({
  value,
  ...textProps
}) => (
  <Text as="span" title={value == null ? undefined : formatInrFull(value)} sx={NUM} {...textProps}>
    {formatInr(value)}
  </Text>
);

// ---------------------------------------------------------------- table cells

/** "₹X used · ₹Y remaining" over a status-coloured bar, with the percentages under it. */
export const UsedRemainingCell: React.FC<{ utilisation: BudgetUtilisation }> = ({ utilisation: u }) => {
  if (u.usedPct == null) {
    return (
      <Text fontSize="sm" color="gray.500" aria-label="No budget allocated">
        —
      </Text>
    );
  }
  return (
    <Box minW="200px" sx={NUM}>
      <Flex justify="space-between" gap={3} fontSize="xs" color="gray.600">
        <Text as="span">
          <Amount value={u.spent} fontWeight="semibold" color="gray.800" /> {COPY.USED_SUFFIX}
        </Text>
        <Text as="span">
          <Amount value={u.remaining} fontWeight="semibold" color="gray.800" /> {COPY.REMAINING_SUFFIX}
        </Text>
      </Flex>
      <Box
        h="8px"
        my={1.5}
        bg={COLORS.TRACK_BY_STATUS[u.status]}
        borderRadius="full"
        overflow="hidden"
        role="img"
        aria-label={`${STATUS_LABELS[u.status]}: ${formatPct(u.usedPct)} ${COPY.USED_SUFFIX}`}
      >
        <Box h="full" w={`${u.usedPct}%`} bg={COLORS.STATUS[u.status]} borderRadius="full" />
      </Box>
      <Flex justify="space-between" gap={3} fontSize="xs" color="gray.500">
        <Text as="span">
          {formatPct(u.usedPct)} {COPY.USED_SUFFIX}
        </Text>
        <Text as="span">
          {formatPct(u.remainingPct)} {COPY.REMAINING_SUFFIX}
        </Text>
      </Flex>
    </Box>
  );
};

/** Status label, % used and a thin bar — the API Key table's status column. */
export const StatusUtilisationCell: React.FC<{ utilisation: BudgetUtilisation }> = ({ utilisation: u }) => (
  <Box minW="200px">
    <Flex justify="space-between" align="center" gap={3}>
      <StatusMarker status={u.status} fontSize="xs" />
      <Text fontSize="xs" color="gray.600" sx={NUM}>
        {formatPct(u.usedPct)}
      </Text>
    </Flex>
    <Box h="6px" mt={1.5} bg={COLORS.TRACK} borderRadius="full" overflow="hidden" aria-hidden>
      <Box h="full" w={`${u.usedPct ?? 0}%`} bg={COLORS.STATUS[u.status]} borderRadius="full" />
    </Box>
  </Box>
);

/** Legend for the utilisation bar colours (No Budget has no bar). */
export const StatusLegend: React.FC = () => (
  <HStack
    spacing={3}
    fontSize="xs"
    color="gray.600"
    flexWrap="wrap"
    display={{ base: "none", lg: "flex" }}
    aria-label="Utilisation bar colours"
  >
    {USAGE_BUDGET.LEGEND_STATUSES.map((status) => (
      <HStack key={status} spacing={1.5}>
        <Box w="10px" h="10px" borderRadius="2px" bg={COLORS.STATUS[status]} aria-hidden />
        <Text as="span">{STATUS_LABELS[status]}</Text>
      </HStack>
    ))}
  </HStack>
);
