import { Badge, Box, Code, HStack, Text, Tooltip } from "@chakra-ui/react";
import React from "react";
import { EMPTY_VALUE } from "../../utils/valueFormatters";

type BadgeDef = { label: string; colorScheme: string };

const STATUS_BADGES: Record<string, BadgeDef> = {
  active: { label: "Active", colorScheme: "green" },
  suspended: { label: "Suspended", colorScheme: "orange" },
  retired: { label: "Retired", colorScheme: "gray" },
  draft: { label: "Draft", colorScheme: "blue" },
  review_failed: { label: "Review failed", colorScheme: "red" },
  published: { label: "Published", colorScheme: "green" },
  deprecated: { label: "Deprecated", colorScheme: "orange" },
  disabled: { label: "Disabled", colorScheme: "gray" },
  queued: { label: "Queued", colorScheme: "gray" },
  running: { label: "Running", colorScheme: "blue" },
  completed: { label: "Completed", colorScheme: "green" },
  failed: { label: "Failed", colorScheme: "red" },
  cancelled: { label: "Cancelled", colorScheme: "orange" },
  expired: { label: "Expired", colorScheme: "red" },
  // A Playground turn before its run exists, and one whose request failed.
  starting: { label: "Starting", colorScheme: "gray" },
  error: { label: "Error", colorScheme: "red" },
};

/** Lifecycle badge for servers, tools, agents, versions and runs. */
export function StatusBadge({ status }: Readonly<{ status: string }>) {
  const def = STATUS_BADGES[status] ?? { label: status, colorScheme: "gray" };
  return (
    <Badge colorScheme={def.colorScheme} fontSize="xs" px={2} py={0.5} borderRadius="md">
      {def.label}
    </Badge>
  );
}

const TOOL_STATUS_TIPS: Record<string, string> = {
  draft: "Not callable yet: test it and approve it to publish it.",
  review_failed: "Not callable: the review failed. Fix it, test it again and approve it.",
  disabled: "Not callable: disabled by its owner. Enabling it makes it a draft to review again.",
};

/** A version still being reviewed: it can be edited, tested and approved. */
export function isInReview(status: string): boolean {
  return status === "draft" || status === "review_failed";
}

/** A tool's review status; agents call published tools only. */
export function ToolStatusBadge({ status }: Readonly<{ status: string }>) {
  const tip = TOOL_STATUS_TIPS[status];
  if (!tip) return <StatusBadge status={status} />;
  return (
    <Tooltip label={tip} hasArrow placement="top">
      <span>
        <StatusBadge status={status} />
      </span>
    </Tooltip>
  );
}

/** A tool's status, plus "Not on server" while its server no longer lists it. */
export function ToolState({ status, removed = false }: Readonly<{ status: string; removed?: boolean }>) {
  return (
    <HStack spacing={1} flexWrap="wrap">
      <ToolStatusBadge status={status} />
      {removed ? (
        <Badge colorScheme="red" fontSize="xs" px={2} py={0.5} borderRadius="md" title="The server no longer lists this tool; it isn't called until it is listed again.">
          Not on server
        </Badge>
      ) : null}
    </HStack>
  );
}

export function SideEffectBadge({ sideEffect }: Readonly<{ sideEffect: string }>) {
  const write = sideEffect === "write";
  return (
    <Badge colorScheme={write ? "orange" : "teal"} fontSize="xs" px={2} py={0.5} borderRadius="md">
      {write ? "Write" : "Read"}
    </Badge>
  );
}

export const SOURCE_TYPE_LABELS: Record<string, string> = {
  mcp_remote: "MCP",
  openapi: "OpenAPI",
  custom_python: "Python",
};

/** First 12 hex characters, full value on hover. */
export function ShortHash({ value }: Readonly<{ value: string | null | undefined }>) {
  if (!value) {
    return (
      <Text as="span" fontSize="sm" color="ink.400">
        {EMPTY_VALUE}
      </Text>
    );
  }
  return (
    <Tooltip label={value} hasArrow placement="top" maxW="none">
      <Code fontSize="xs" tabIndex={0}>
        {value.slice(0, 12)}
      </Code>
    </Tooltip>
  );
}

/** Read-only pretty JSON block. */
export function JsonBlock({
  value,
  maxH = "320px",
  label,
}: Readonly<{ value: unknown; maxH?: string; label: string }>) {
  return (
    <Box
      as="pre"
      role="region"
      aria-label={label}
      tabIndex={0}
      fontFamily="mono"
      fontSize="xs"
      whiteSpace="pre-wrap"
      wordBreak="break-word"
      bg="ink.50"
      borderWidth="1px"
      borderColor="ink.200"
      borderRadius="md"
      p={3}
      maxH={maxH}
      overflowY="auto"
    >
      {JSON.stringify(value, null, 2)}
    </Box>
  );
}

export function formatCount(value: number): string {
  return value.toLocaleString("en-US");
}


/** Shown when a registry list stopped at the server's row limit (REGISTRY_LIST_LIMIT). */
export function ListCutNotice({ count, what }: Readonly<{ count: number; what: string }>) {
  return (
    <Text fontSize="sm" color="orange.700" role="status">
      {`Only the first ${count.toLocaleString()} ${what} are listed.`}
    </Text>
  );
}
