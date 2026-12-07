import { Box, Center, Flex, HStack, Text, Tooltip } from "@chakra-ui/react";
import React from "react";
import { formatModelTaskTypeLabel } from "../../config/constants";
import { useNearingExhaustionPct } from "../../hooks/useNearingExhaustionPct";
import { formatPercent } from "../../utils/meteringFormatters";
import {
  USAGE_SPEND_ACCENT,
  USAGE_SPEND_DANGER,
  USAGE_SPEND_WARNING,
  formatSpendMoney,
  formatSpendUnit,
  formatSpendUnitCompact,
  formatSpendUnitExact,
  spendBarColor,
  tenantAvatarBg,
  tenantInitials,
} from "../../utils/usageSpendHelpers";

export type RatioBarCaptionTone = "over" | "warn" | "muted";
/** "topRight": used amount top-right, available amount bottom-left, with a hover tooltip. */
export type RatioBarLayout = "standard" | "topRight";

/** Token quota bars turn amber from this much used; budgets use the configured threshold. */
const QUOTA_WARNING_PCT = 90;

export function RatioBar({
  pct,
  warnAtPct,
  main,
  of,
  caption,
  captionTone,
  layout = "standard",
  tooltip,
}: Readonly<{
  pct: number;
  /** The bar turns amber from this much used. */
  warnAtPct: number;
  main: string;
  of?: string;
  caption: string;
  captionTone?: RatioBarCaptionTone;
  layout?: RatioBarLayout;
  /** Hover tooltip over the bar itself, e.g. "72% used · 28% remaining". */
  tooltip?: string;
}>) {
  const fillPct = Math.min(Math.max(pct, 0), 100);
  // Keep a visible sliver for tiny-but-nonzero usage that would otherwise round to a 0px fill.
  const visualFillPct = fillPct > 0 && fillPct < 2 ? 2 : fillPct;
  const captionColor =
    captionTone === "over" ? USAGE_SPEND_DANGER : captionTone === "warn" ? USAGE_SPEND_WARNING : "gray.500";
  const captionWeight = captionTone === "over" || captionTone === "warn" ? "semibold" : "normal";

  const bar = (
    <Box
      h="6px"
      borderRadius="3px"
      bg="gray.200"
      borderWidth="1px"
      borderColor="gray.300"
      overflow="hidden"
    >
      <Box h="100%" w={`${visualFillPct}%`} bg={spendBarColor(pct, warnAtPct)} borderRadius="3px" />
    </Box>
  );
  const wrappedBar = tooltip ? (
    <Tooltip label={tooltip} hasArrow placement="top" openDelay={200}>
      <Box>{bar}</Box>
    </Tooltip>
  ) : (
    bar
  );

  if (layout === "topRight") {
    return (
      <Box minW="170px">
        <Flex justify="flex-end" fontSize="12.5px" mb="6px" whiteSpace="nowrap">
          <Text fontWeight="semibold">{main}</Text>
        </Flex>
        {wrappedBar}
        <Text
          fontSize="11.5px"
          mt="5px"
          color={captionColor}
          fontWeight={captionWeight}
          textAlign="left"
          whiteSpace="nowrap"
          overflow="hidden"
          textOverflow="ellipsis"
        >
          {caption}
        </Text>
      </Box>
    );
  }

  return (
    <Box minW="170px">
      <Flex align="baseline" gap="10px" fontSize="12.5px" mb="6px" whiteSpace="nowrap">
        <Text fontWeight="semibold">{main}</Text>
        <Text color="gray.500" fontWeight="normal" ml="auto">
          {of}
        </Text>
      </Flex>
      {wrappedBar}
      <Text
        fontSize="11.5px"
        mt="5px"
        color={captionColor}
        fontWeight={captionWeight}
        whiteSpace="nowrap"
        overflow="hidden"
        textOverflow="ellipsis"
      >
        {caption}
      </Text>
    </Box>
  );
}

export function ratioTooltip(pct: number): string {
  const used = Math.max(0, Math.round(pct));
  const remaining = Math.max(0, Math.round(100 - pct));
  return `${used}% used · ${remaining}% remaining`;
}

export function BudgetCell({
  limit,
  spent,
  remaining,
  currency,
  layout = "standard",
}: Readonly<{
  limit: number;
  spent: number;
  remaining: number;
  currency: string;
  layout?: RatioBarLayout;
}>) {
  const nearingPct = useNearingExhaustionPct();
  // From the exact amounts: the API's percentageUsed is rounded to 0.1, which
  // would move 79.95% into Nearing Exhaustion and 99.95% into Exhausted.
  const pct = limit > 0 ? (spent / limit) * 100 : 0;
  const over = spent - limit;
  const exhausted = over > 0 || pct >= 100;

  if (layout === "topRight") {
    const caption =
      over > 0
        ? `${formatSpendMoney(over, currency)} over budget`
        : `${formatSpendMoney(remaining, currency)} available`;
    let tone: RatioBarCaptionTone = "muted";
    if (exhausted) tone = "over";
    else if (pct >= nearingPct) tone = "warn";
    return (
      <RatioBar
        pct={pct}
        warnAtPct={nearingPct}
        main={formatSpendMoney(spent, currency)}
        caption={caption}
        captionTone={tone}
        layout="topRight"
        tooltip={ratioTooltip(pct)}
      />
    );
  }

  let caption: string;
  let tone: RatioBarCaptionTone = "muted";
  if (over > 0) {
    caption = `${formatSpendMoney(over, currency)} over budget`;
    tone = "over";
  } else if (exhausted) {
    caption = `${formatSpendMoney(remaining, currency)} left · ${pct.toFixed(0)}% used`;
    tone = "over";
  } else if (pct >= nearingPct) {
    caption = `${formatSpendMoney(remaining, currency)} left · ${pct.toFixed(0)}% used`;
    tone = "warn";
  } else {
    caption = `${formatSpendMoney(remaining, currency)} left`;
  }

  return (
    <RatioBar
      pct={pct}
      warnAtPct={nearingPct}
      main={`${pct.toFixed(0)}% used`}
      of={`of ${formatSpendMoney(limit, currency)}`}
      caption={caption}
      captionTone={tone}
    />
  );
}

export function UsageCell({
  consumed,
  quotaLimit,
  remaining,
  percentage,
  unit,
  layout = "standard",
  compact = false,
}: Readonly<{
  consumed: number;
  quotaLimit?: number | null;
  remaining?: number | null;
  percentage?: number | null;
  unit: string;
  layout?: RatioBarLayout;
  compact?: boolean;
}>) {
  const limit = quotaLimit ?? 0;
  const used = consumed ?? 0;
  const left = remaining ?? Math.max(0, limit - used);
  const pct = percentage ?? (limit > 0 ? (used / limit) * 100 : 0);
  const fmt = compact ? formatSpendUnitCompact : formatSpendUnit;
  const exactTooltip = `${formatSpendUnitExact(used, unit)} of ${formatSpendUnitExact(limit, unit)} · ${ratioTooltip(pct)}`;

  if (layout === "topRight") {
    let tone: RatioBarCaptionTone = "muted";
    if (pct >= 100) tone = "over";
    else if (pct >= QUOTA_WARNING_PCT) tone = "warn";
    return (
      <RatioBar
        pct={pct}
        warnAtPct={QUOTA_WARNING_PCT}
        main={fmt(used, unit)}
        caption={`${fmt(Math.max(left, 0), unit)} available`}
        captionTone={tone}
        layout="topRight"
        tooltip={compact ? exactTooltip : ratioTooltip(pct)}
      />
    );
  }

  return (
    <RatioBar
      pct={pct}
      warnAtPct={QUOTA_WARNING_PCT}
      main={fmt(used, unit)}
      of={`of ${fmt(limit, unit)}`}
      caption={`${fmt(Math.max(left, 0), unit)} left · ${pct.toFixed(0)}%`}
      tooltip={compact ? exactTooltip : undefined}
    />
  );
}

export function TierBadge({ label }: { label: string }) {
  return (
    <Text
      fontSize="10px"
      fontWeight="bold"
      letterSpacing="0.03em"
      bg="gray.50"
      borderWidth="1px"
      borderColor="gray.200"
      color="gray.600"
      px="9px"
      py="3px"
      borderRadius="5px"
      display="inline-block"
    >
      {label.toUpperCase()}
    </Text>
  );
}

export function TenantAvatar({
  name,
  size = "sm",
}: {
  name: string;
  size?: "sm" | "md";
}) {
  const dim = size === "md" ? "36px" : "26px";
  const fontSize = size === "md" ? "14px" : "11px";
  return (
    <Center
      w={dim}
      h={dim}
      borderRadius="full"
      bg={tenantAvatarBg(name)}
      color="white"
      fontSize={fontSize}
      fontWeight="bold"
      flexShrink={0}
    >
      {tenantInitials(name)}
    </Center>
  );
}

/** Share of a token total or of usage cost, as on the parent drill-down mocks. */
export function TokenShareBar({
  pct,
  decimals,
}: Readonly<{
  pct: number;
  /** Rounded decimals for the label (Model tab: 1). Unset keeps the 2-decimal Usage & Spend format. */
  decimals?: number;
}>) {
  const fill = Math.min(Math.max(pct, 0), 100);
  const visualFill = fill > 0 && fill < 2 ? 2 : fill;
  return (
    <HStack spacing={3} flex="1" minW={0}>
      <Box flex="1" h="6px" borderRadius="full" bg="gray.200" overflow="hidden">
        <Box h="100%" w={`${visualFill}%`} bg={USAGE_SPEND_ACCENT} borderRadius="full" />
      </Box>
      <Text fontSize="sm" color="gray.600" minW="58px" textAlign="right">
        {decimals == null ? `${pct.toFixed(2)}%` : formatPercent(pct, decimals)}
      </Text>
    </HStack>
  );
}

export function TaskTypeLabel({
  taskType,
  color,
  fontSize = "13px",
  fontWeight = "medium",
}: {
  taskType: string;
  color: string;
  fontSize?: string;
  fontWeight?: string;
}) {
  const label = formatModelTaskTypeLabel(taskType);
  return (
    <HStack spacing={2} fontSize={fontSize} fontWeight={fontWeight} minW={0}>
      <Box w="8px" h="8px" borderRadius="full" bg={color} flexShrink={0} />
      <Tooltip label={label} hasArrow placement="top" openDelay={400}>
        <Text noOfLines={1}>{label}</Text>
      </Tooltip>
    </HStack>
  );
}
