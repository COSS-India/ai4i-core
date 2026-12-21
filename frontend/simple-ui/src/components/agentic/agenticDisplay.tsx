import { Badge, Box, Code, Text, Tooltip } from "@chakra-ui/react";
import React from "react";

type BadgeDef = { label: string; colorScheme: string };

const STATUS_BADGES: Record<string, BadgeDef> = {
  active: { label: "Active", colorScheme: "green" },
  suspended: { label: "Suspended", colorScheme: "orange" },
  retired: { label: "Retired", colorScheme: "gray" },
  blocked: { label: "Blocked", colorScheme: "red" },
  draft: { label: "Draft", colorScheme: "blue" },
  published: { label: "Published", colorScheme: "green" },
  deprecated: { label: "Deprecated", colorScheme: "orange" },
  queued: { label: "Queued", colorScheme: "gray" },
  running: { label: "Running", colorScheme: "blue" },
  completed: { label: "Completed", colorScheme: "green" },
  failed: { label: "Failed", colorScheme: "red" },
  cancelled: { label: "Cancelled", colorScheme: "orange" },
  expired: { label: "Expired", colorScheme: "red" },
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

/** Drift detection blocks a tool when its upstream definition changes or disappears. */
export function ToolStatusBadge({ status }: Readonly<{ status: string }>) {
  if (status !== "blocked") return <StatusBadge status={status} />;
  return (
    <Tooltip
      label="Calls fail until a new version is published and agents bind it."
      hasArrow
      placement="top"
    >
      <Badge colorScheme="red" fontSize="xs" px={2} py={0.5} borderRadius="md">
        Blocked: definition changed upstream
      </Badge>
    </Tooltip>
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
};

/** First 12 hex characters, full value on hover. */
export function ShortHash({ value }: Readonly<{ value: string | null | undefined }>) {
  if (!value) {
    return (
      <Text as="span" fontSize="sm" color="ink.400">
        —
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
