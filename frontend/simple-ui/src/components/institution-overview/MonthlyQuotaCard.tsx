import { Box, Card, CardBody, Flex, Heading, HStack, SimpleGrid, Text, Tooltip } from "@chakra-ui/react";
import React from "react";
import { INSTITUTION_OVERVIEW, type QuotaStatus } from "../../config/institutionOverviewConstants";
import type { InstitutionOverview, TaskQuota } from "../../types/institutionOverview";
import { joinNames, quotaStatus } from "../../utils/institutionOverviewModel";
import { formatCalendarMonth, monthOfDayKey } from "../../utils/meteringDateRange";
import { formatCount, formatPct } from "../../utils/usageBudgetFormat";
import { NUM } from "../usage-budget/BudgetPrimitives";

const { COPY, COLORS } = INSTITUTION_OVERVIEW;

/** "1 Jan" or, with the year, "1 Jan 2027", for an IST day key. */
function formatResetDay(day: string, withYear: boolean): string {
  return new Date(`${day}T00:00:00.000Z`).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    ...(withYear ? { year: "numeric" } : {}),
    timeZone: "UTC",
  });
}

interface TaskWithStatus {
  task: TaskQuota;
  status: QuotaStatus;
}

const QUOTA_STATUS_ORDER: Record<QuotaStatus, number> = { exhausted: 0, nearing: 1, within: 2, unused: 3 };

/** Tasks with their status, most used first so problems lead. */
export function rankQuotas(tasks: TaskQuota[], nearingPct: number): TaskWithStatus[] {
  const share = (t: TaskQuota) => (t.quota > 0 ? t.used / t.quota : 1);
  return tasks
    .map((task) => ({ task, status: quotaStatus(task, nearingPct) }))
    .sort((a, b) => QUOTA_STATUS_ORDER[a.status] - QUOTA_STATUS_ORDER[b.status] || share(b.task) - share(a.task));
}

/** Banner above the KPI band when any task type is exhausted or nearing exhaustion. */
export const QuotaAlertBanner: React.FC<{ quotas: TaskWithStatus[]; resetsOn: string }> = ({ quotas, resetsOn }) => {
  const exhausted = quotas.filter((q) => q.status === "exhausted").map((q) => q.task.taskType);
  const nearing = quotas.filter((q) => q.status === "nearing").map((q) => q.task.taskType);
  if (exhausted.length === 0 && nearing.length === 0) return null;
  const tone = COLORS.ALERT[exhausted.length ? "exhausted" : "nearing"];

  return (
    <Box role="status" bg={tone.bg} borderWidth="1px" borderColor={tone.border} color={tone.text} borderRadius="md" px={3} py={2} fontSize="sm">
      {exhausted.length ? <Text as="b">{COPY.ALERT_EXHAUSTED(joinNames(exhausted))}</Text> : null}{" "}
      {nearing.length ? (
        <>
          <Text as="b">{joinNames(nearing)}</Text> {COPY.ALERT_NEARING}
        </>
      ) : null}{" "}
      {COPY.ALERT_TAIL(formatResetDay(resetsOn, true))}
    </Box>
  );
};

const QuotaTile: React.FC<TaskWithStatus> = ({ task, status }) => {
  const tone = COLORS.QUOTA[status];
  const usedPct = task.quota > 0 ? Math.min(100, (task.used / task.quota) * 100) : 100;
  const remaining = Math.max(0, task.quota - task.used);
  const statusLabel = status === "unused" ? COPY.NOT_USED_YET : status === "within" ? null : COPY.STATUS[status];
  const pctOf = (n: number) => formatPct(Math.round(n * 10) / 10);

  return (
    <Flex
      direction="column"
      gap={2}
      px={3.5}
      py={3}
      borderWidth="1px"
      borderRadius="lg"
      borderColor={tone.tileBorder}
      bg={tone.tileBg}
      sx={NUM}
      title={`${task.taskType}: ${formatCount(task.used)} of ${formatCount(task.quota)} ${task.unit} ${COPY.USED}`}
    >
      <Flex justify="space-between" align="baseline" gap={2}>
        <Text fontSize="sm" fontWeight="semibold" color="gray.800" whiteSpace="nowrap">
          {task.taskType}
          {statusLabel ? (
            <Text as="span" fontSize="xs" fontWeight="medium" color={tone.text}>
              {" "}
              · {statusLabel}
            </Text>
          ) : null}
        </Text>
        <Text fontSize="xs" fontWeight="medium" color="gray.800" whiteSpace="nowrap">
          <Text as="span" color="gray.500" fontWeight="normal">
            {COPY.QUOTA_LABEL}
          </Text>{" "}
          {formatCount(task.quota)} {task.unit}
        </Text>
      </Flex>
      <Flex justify="space-between" fontSize="xs" color="gray.500">
        <Text as="span">
          <Text as="b" fontSize="sm" color="gray.800">
            {formatCount(task.used)}
          </Text>{" "}
          {COPY.USED}
        </Text>
        <Text as="span">
          <Text as="b" fontSize="sm" color="gray.800">
            {formatCount(remaining)}
          </Text>{" "}
          {COPY.REMAINING}
        </Text>
      </Flex>
      <Box
        h="6px"
        borderRadius="full"
        overflow="hidden"
        bg={tone.track}
        role="progressbar"
        aria-label={`${task.taskType} quota ${COPY.USED}`}
        aria-valuenow={Math.round(usedPct)}
        aria-valuemin={0}
        aria-valuemax={100}
      >
        <Box h="full" w={`${usedPct}%`} bg={tone.bar} borderRadius="full" />
      </Box>
      <Flex justify="space-between" fontSize="xs" color="gray.500">
        <Text as="span">
          {pctOf(usedPct)} {COPY.USED}
        </Text>
        <Text as="span">
          {pctOf(100 - usedPct)} {COPY.REMAINING}
        </Text>
      </Flex>
    </Flex>
  );
};

const LEGEND: { status: Exclude<QuotaStatus, "unused">; label: string }[] = [
  { status: "exhausted", label: COPY.STATUS.exhausted },
  { status: "nearing", label: COPY.STATUS.nearing },
  { status: "within", label: COPY.STATUS.within },
];

/** Monthly quota per task type for the current billing month, from the institution's tier. */
const MonthlyQuotaCard: React.FC<{ quota: InstitutionOverview["quota"]; quotas: TaskWithStatus[] }> = ({ quota, quotas }) => (
  <Card variant="outline" borderColor="gray.200" bg="white" shadow="sm" as="section" aria-label={COPY.QUOTA_TITLE}>
    <CardBody px={5} py={4}>
      <Flex justify="space-between" align="flex-start" gap={3} wrap="wrap">
        <Box>
          <HStack spacing={2.5}>
            <Heading as="h2" fontSize="md" fontWeight="semibold" color="gray.800">
              {COPY.QUOTA_TITLE}
            </Heading>
            <Tooltip label={COPY.TIER_TIP} hasArrow placement="top" openDelay={200}>
              <Text
                as="span"
                fontSize="xs"
                fontWeight="medium"
                px={2.5}
                lineHeight="22px"
                borderRadius="full"
                borderWidth="1px"
                color={COLORS.TIER_TAG.color}
                bg={COLORS.TIER_TAG.bg}
                borderColor={COLORS.TIER_TAG.border}
                whiteSpace="nowrap"
              >
                {quota.tier}
              </Text>
            </Tooltip>
          </HStack>
          <Text fontSize="xs" color="gray.500" mt={0.5}>
            {COPY.QUOTA_META(formatCalendarMonth(monthOfDayKey(quota.monthStart)), formatResetDay(quota.resetsOn, false))}
          </Text>
        </Box>
        <HStack spacing={3.5} fontSize="xs" color="gray.600" alignSelf="center" aria-label="Quota status legend">
          {LEGEND.map((l) => (
            <HStack key={l.status} spacing={1.5}>
              <Box w="8px" h="8px" borderRadius="2px" bg={COLORS.QUOTA[l.status].bar} />
              <Text as="span">{l.label}</Text>
            </HStack>
          ))}
        </HStack>
      </Flex>
      <SimpleGrid columns={{ base: 1, md: 2, xl: 3 }} spacing={3} mt={3}>
        {quotas.map((q) => (
          <QuotaTile key={q.task.taskType} {...q} />
        ))}
      </SimpleGrid>
    </CardBody>
  </Card>
);

export default MonthlyQuotaCard;
