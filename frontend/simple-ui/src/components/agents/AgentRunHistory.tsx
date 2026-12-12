import { Alert, AlertDescription, AlertIcon, Box, Button, Code, HStack, Text } from "@chakra-ui/react";
import { RepeatIcon } from "@chakra-ui/icons";
import { useInfiniteQuery } from "@tanstack/react-query";
import React, { useMemo, useState } from "react";
import DataTable, { type DataTableColumn } from "../common/table";
import { ShortHash, StatusBadge, formatCount } from "../agentic/agenticDisplay";
import { listRuns, RUN_STATUSES, type RunStatus, type RunSummary } from "../../services/agentRunsService";
import { parseAgenticError } from "../../utils/agenticErrors";
import { EMPTY_VALUE, fmtDate } from "../../utils/valueFormatters";

const PAGE_SIZE = 20;
const ALL = "all";

export const agentRunsKey = (agentId: string) => ["agent-runs", agentId] as const;

function duration(run: RunSummary): string {
  if (!run.ended_at) return EMPTY_VALUE;
  const ms = new Date(run.ended_at).getTime() - new Date(run.created_at).getTime();
  if (!Number.isFinite(ms) || ms < 0) return EMPTY_VALUE;
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}

const COLUMNS: DataTableColumn<RunSummary>[] = [
  { id: "run", header: "Run", grow: 1, cell: (r) => <ShortHash value={r.run_id} /> },
  {
    id: "version",
    header: "Version",
    grow: 1,
    cell: (r) => <Text fontSize="sm">v{r.version}</Text>,
  },
  { id: "status", header: "Status", grow: 1, cell: (r) => <StatusBadge status={r.status} /> },
  {
    id: "tokens",
    header: "Tokens in / out",
    grow: 2,
    align: "right",
    cell: (r) => (
      <Text fontSize="sm">{`${formatCount(r.totals.input_tokens)} / ${formatCount(r.totals.output_tokens)}`}</Text>
    ),
  },
  {
    id: "tools",
    header: "Tool calls",
    grow: 1,
    align: "right",
    cell: (r) => <Text fontSize="sm">{formatCount(r.totals.tool_calls)}</Text>,
  },
  {
    id: "steps",
    header: "Steps",
    grow: 1,
    align: "right",
    cell: (r) => <Text fontSize="sm">{formatCount(r.totals.steps)}</Text>,
  },
  {
    id: "error",
    header: "Error",
    grow: 2,
    cell: (r) =>
      r.error_code ? (
        <Code fontSize="xs">{r.error_code}</Code>
      ) : (
        <Text fontSize="sm" color="ink.400">
          {EMPTY_VALUE}
        </Text>
      ),
  },
  {
    id: "created",
    header: "Started",
    grow: 2,
    cell: (r) => <Text fontSize="sm">{fmtDate(r.created_at)}</Text>,
  },
  {
    id: "duration",
    header: "Duration",
    grow: 1,
    align: "right",
    cell: (r) => <Text fontSize="sm">{duration(r)}</Text>,
  },
];

/** Runs of one agent, newest first; older runs load a page at a time. */
export default function AgentRunHistory({ agentId }: Readonly<{ agentId: string }>) {
  const [status, setStatus] = useState<string>(ALL);

  const query = useInfiniteQuery({
    queryKey: [...agentRunsKey(agentId), status],
    queryFn: ({ pageParam }) =>
      listRuns({
        agent_id: agentId,
        status: status === ALL ? undefined : (status as RunStatus),
        limit: PAGE_SIZE,
        cursor: pageParam,
      }),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const runs = useMemo(() => query.data?.pages.flatMap((p) => p.items) ?? [], [query.data]);
  const loadError = query.isError ? parseAgenticError(query.error, "Could not load runs.") : null;

  return (
    <Box>
      <DataTable
        layout="admin"
        items={runs}
        columns={COLUMNS}
        getRowKey={(r) => r.run_id}
        isLoading={query.isLoading}
        loadingMessage="Loading runs..."
        emptyMessage={status === ALL ? "No runs yet." : "No runs with this status."}
        emptyContent={
          loadError ? (
            <Alert status="error" borderRadius="md">
              <AlertIcon />
              <AlertDescription flex="1">{loadError.message}</AlertDescription>
              <Button size="sm" onClick={() => void query.refetch()}>
                Retry
              </Button>
            </Alert>
          ) : undefined
        }
        filterDefs={[
          {
            id: "status",
            label: "Status",
            type: "select",
            param: "status",
            value: status,
            onChange: setStatus,
            width: { base: "full", sm: "200px" },
            options: [
              { label: "All statuses", value: ALL },
              ...RUN_STATUSES.map((s) => ({ label: s.charAt(0).toUpperCase() + s.slice(1), value: s })),
            ],
          },
        ]}
        hasActiveFilters={status !== ALL}
        onClearFilters={() => setStatus(ALL)}
        filterToolbarRightContent={
          <Button
            size="sm"
            variant="outline"
            leftIcon={<RepeatIcon />}
            onClick={() => void query.refetch()}
            isLoading={query.isRefetching && !query.isFetchingNextPage}
          >
            Refresh
          </Button>
        }
        paginate={false}
      />
      {query.hasNextPage ? (
        <HStack justify="center" mt={3}>
          <Button
            size="sm"
            variant="outline"
            onClick={() => void query.fetchNextPage()}
            isLoading={query.isFetchingNextPage}
            loadingText="Loading..."
          >
            Load older runs
          </Button>
        </HStack>
      ) : null}
    </Box>
  );
}
