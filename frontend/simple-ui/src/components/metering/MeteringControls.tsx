import {
  Box,
  Button,
  ButtonGroup,
  FormControl,
  HStack,
  Select,
  Text,
  VStack,
} from "@chakra-ui/react";
import { RepeatIcon } from "@chakra-ui/icons";
import React, { useEffect, useState } from "react";
import {
  METERING,
  type MeteringSubTab,
} from "../../config/meteringConstants";
import { INSTITUTION } from "../../config/constants";
import type { MeteringPeriod, MeteringTopN } from "../../types/metering";
import { istRangeEndingToday } from "../../utils/meteringDateRange";
import { formatMeteringRefreshTime } from "../../utils/meteringFormatters";
import FieldLabel from "../common/FieldLabel";
import CustomRangePicker from "./CustomRangePicker";
import SegmentedTabBar from "./SegmentedTabBar";

interface MeteringControlsProps {
  /** Selected period; a custom one highlights no preset. */
  period: MeteringPeriod;
  onPeriodChange: (period: MeteringPeriod) => void;
  topN?: MeteringTopN;
  onTopNChange?: (n: MeteringTopN) => void;
  showTopN?: boolean;
  showTenantFilter?: boolean;
  tenantOptions?: { id: string; label: string }[];
  selectedTenantId?: string;
  onTenantChange?: (id: string) => void;
  /** ISO timestamp from the latest metering response; displayed as a live relative age. */
  lastGeneratedAt?: string;
  onRefresh?: () => void;
  isRefreshing?: boolean;
  subTab?: MeteringSubTab;
  onSubTabChange?: (tab: MeteringSubTab) => void;
  showSubTabs?: boolean;
  subTabs?: ReadonlyArray<{ id: MeteringSubTab; label: string }>;
}

const MeteringControls: React.FC<MeteringControlsProps> = ({
  period,
  onPeriodChange,
  topN,
  onTopNChange,
  showTopN = false,
  showTenantFilter = false,
  tenantOptions = [],
  selectedTenantId = "",
  onTenantChange,
  lastGeneratedAt,
  onRefresh,
  isRefreshing,
  subTab,
  onSubTabChange,
  showSubTabs = false,
  subTabs = METERING.SUB_TABS,
}) => {
  const [nowMs, setNowMs] = useState(() => Date.now());

  useEffect(() => {
    if (!lastGeneratedAt) return;
    const id = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [lastGeneratedAt]);

  const lastRefreshed = lastGeneratedAt
    ? formatMeteringRefreshTime(lastGeneratedAt, nowMs)
    : null;
  const last30Days = istRangeEndingToday(30, nowMs);
  const isLast30Days =
    period.key === "custom" &&
    period.range.from === last30Days.from &&
    period.range.to === last30Days.to;

  return (
  <VStack align="stretch" spacing={3}>
    <HStack spacing={2} flexWrap="wrap">
      <ButtonGroup size="sm" isAttached variant="outline" flexWrap="wrap">
        {METERING.PERIODS.map((opt) => {
          const isActive = period.key === opt.key;
          return (
            <Button
              key={opt.key}
              onClick={() => onPeriodChange({ key: opt.key })}
              colorScheme={isActive ? "orange" : "gray"}
              variant={isActive ? "solid" : "outline"}
              fontWeight={isActive ? "semibold" : "normal"}
              borderRadius="full"
            >
              {opt.label}
            </Button>
          );
        })}
        <Button
          onClick={() => onPeriodChange({ key: "custom", range: last30Days })}
          colorScheme={isLast30Days ? "orange" : "gray"}
          variant={isLast30Days ? "solid" : "outline"}
          fontWeight={isLast30Days ? "semibold" : "normal"}
          borderRadius="full"
        >
          {METERING.LAST_30_DAYS_LABEL}
        </Button>
      </ButtonGroup>
      <CustomRangePicker
        appliedRange={period.key === "custom" && !isLast30Days ? period.range : null}
        onApply={(range) => onPeriodChange({ key: "custom", range })}
        onClear={() => onPeriodChange(METERING.DEFAULTS.PERIOD)}
      />
    </HStack>

    <HStack spacing={3} flexWrap="wrap" justify="space-between" align="flex-end">
      <HStack spacing={3} flexWrap="wrap" align="flex-end">
        {showTenantFilter ? (
          <FormControl w="200px">
            <FieldLabel>{INSTITUTION}</FieldLabel>
            <Select
              size="sm"
              value={selectedTenantId}
              onChange={(e) => onTenantChange?.(e.target.value)}
              bg="surface"
              aria-label={INSTITUTION}
            >
              <option value="">{METERING.CONTROLS.ALL_TENANTS}</option>
              {tenantOptions.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.label}
                </option>
              ))}
            </Select>
          </FormControl>
        ) : null}

        {showSubTabs && subTab && onSubTabChange ? (
          <SegmentedTabBar
            options={[...subTabs]}
            activeId={subTab}
            onChange={onSubTabChange}
          />
        ) : null}

        {showTopN && topN != null && onTopNChange ? (
          <Select
            size="sm"
            w="120px"
            value={topN}
            onChange={(e) => onTopNChange(Number(e.target.value) as MeteringTopN)}
            bg="surface"
          >
            {METERING.TOP_N_OPTIONS.map((n) => (
              <option key={n} value={n}>
                {METERING.CONTROLS.TOP_N_PREFIX} {n}
              </option>
            ))}
          </Select>
        ) : null}
      </HStack>

      <VStack align="flex-end" spacing={1}>
        {lastRefreshed ? (
          <HStack spacing={1.5} align="center">
            <Box w={2} h={2} borderRadius="full" bg="green.400" flexShrink={0} />
            <Text fontSize="xs" color="neutral.500" fontStyle="italic">
              {METERING.CONTROLS.LAST_REFRESHED_PREFIX} {lastRefreshed}
            </Text>
          </HStack>
        ) : null}
        {onRefresh ? (
          <Button
            size="xs"
            leftIcon={<RepeatIcon />}
            variant="ghost"
            onClick={onRefresh}
            isLoading={isRefreshing}
            color="neutral.500"
          >
            {METERING.CONTROLS.REFRESH}
          </Button>
        ) : null}
      </VStack>
    </HStack>
  </VStack>
  );
};

export default MeteringControls;
