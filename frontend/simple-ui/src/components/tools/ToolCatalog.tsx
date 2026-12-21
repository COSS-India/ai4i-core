import {
  Alert,
  AlertDescription,
  AlertIcon,
  Box,
  Button,
  Text,
} from "@chakra-ui/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import React, { useMemo, useState } from "react";
import DataTable, {
  DEFAULT_PAGE_SIZE_OPTIONS,
  type DataTableColumn,
} from "../common/table";
import {
  ListCutNotice,
  SOURCE_TYPE_LABELS,
  SideEffectBadge,
  ToolStatusBadge,
} from "../agentic/agenticDisplay";
import VisibilityControl, {
  NOT_PUBLISHED_BLOCKS_SHARING,
  OwnerCell,
  VisibilityBadge,
} from "../agentic/VisibilityControl";
import { useRegistryFilters } from "../agentic/useRegistryFilters";
import ToolVersionsDrawer from "./ToolVersionsDrawer";
import {
  agentRegistryKeys,
  listTools,
  type ToolCatalogItem,
} from "../../services/agentRegistryService";
import { parseAgenticError } from "../../utils/agenticErrors";
import { EMPTY_VALUE } from "../../utils/valueFormatters";

const OWNER_LABELS = {
  all: "All tools",
  mine: "My tools",
  shared: "Platform and shared",
} as const;

const CREDENTIAL_BLOCKS_SHARING =
  "Can't be shared: this tool signs in with your institution's credential, which other institutions must never use.";

/** Built outside the component so the cell renderers are not recreated as nested components. */
function buildColumns(
  canManage: boolean,
  onVisibilityChanged: () => Promise<void>,
  institutionName: ((tenantId: number | null) => string) | undefined,
): DataTableColumn<ToolCatalogItem>[] {
  return [
    {
      id: "name",
      header: "Name",
      grow: 2,
      sortable: true,
      sortAccessor: (t) => t.name,
      cell: (t) => (
        <Text
          fontSize="sm"
          fontWeight="medium"
          fontFamily="mono"
          isTruncated
          title={t.description ?? undefined}
        >
          {t.name}
        </Text>
      ),
    },
    {
      id: "type",
      header: "Type",
      grow: 1,
      cell: (t) => (
        <Text fontSize="sm">
          {SOURCE_TYPE_LABELS[t.tool_server.source_type] ??
            t.tool_server.source_type}
        </Text>
      ),
    },
    {
      id: "server",
      header: "Server",
      grow: 2,
      sortable: true,
      sortAccessor: (t) => t.tool_server.name,
      cell: (t) => (
        <Text fontSize="sm" isTruncated title={t.tool_server.name}>
          {t.tool_server.name}
        </Text>
      ),
    },
    {
      id: "endpoint",
      header: "Endpoint",
      grow: 3,
      cell: (t) => (
        <Text
          fontSize="sm"
          fontFamily="mono"
          isTruncated
          title={t.tool_server.endpoint_url}
        >
          {t.tool_server.endpoint_url}
        </Text>
      ),
    },
    {
      id: "side_effect",
      header: "Effect",
      grow: 1,
      truncate: false,
      cell: (t) =>
        t.side_effect ? (
          <SideEffectBadge sideEffect={t.side_effect} />
        ) : (
          <Text fontSize="sm">{EMPTY_VALUE}</Text>
        ),
    },
    {
      id: "status",
      header: "Status",
      grow: 1,
      truncate: false,
      cell: (t) => <ToolStatusBadge status={t.status} />,
    },
    {
      id: "published",
      header: "Published",
      grow: 1,
      sortable: true,
      sortAccessor: (t) => t.latest_published_version ?? 0,
      cell: (t) => (
        <Text
          fontSize="sm"
          color={t.latest_published_version === null ? "ink.400" : undefined}
        >
          {t.latest_published_version === null
            ? "None"
            : `v${t.latest_published_version}`}
        </Text>
      ),
    },
    {
      id: "owner",
      header: "Owner",
      grow: 1,
      truncate: false,
      cell: (t) => <OwnerCell owned={t.owned} tenantId={t.tenant_id} institutionName={institutionName} />,
    },
    {
      id: "visibility",
      header: "Visibility",
      grow: 1,
      truncate: false,
      cell: (t) =>
        !t.owned ? (
          t.tenant_id !== null ? <VisibilityBadge visibility={t.visibility} /> : null
        ) : (
          <VisibilityControl
            target="tool"
            id={t.id}
            name={t.name}
            visibility={t.visibility}
            canChange={canManage && t.owned}
            blockedReason={
              t.credential_attached
                ? CREDENTIAL_BLOCKS_SHARING
                : t.latest_published_version === null
                  ? NOT_PUBLISHED_BLOCKS_SHARING
                  : undefined
            }
            onChanged={onVisibilityChanged}
          />
        ),
    },
  ];
}

type ToolCatalogProps = { canManage: boolean };

/**
 * Every tool the institution can use, across servers: its own, platform-wide
 * ones and the ones other institutions share. Rows open the tool's versions.
 */
export default function ToolCatalog({ canManage }: Readonly<ToolCatalogProps>) {
  const queryClient = useQueryClient();
  const [search, setSearch] = useState("");
  const filters = useRegistryFilters(OWNER_LABELS);
  const { owner, tenantId } = filters;
  const [selected, setSelected] = useState<ToolCatalogItem | null>(null);

  const toolsQuery = useQuery({
    queryKey: agentRegistryKeys.tools(owner, tenantId),
    queryFn: () => listTools(owner, tenantId),
    staleTime: 30 * 1000,
  });
  const tools = useMemo(() => toolsQuery.data?.items ?? [], [toolsQuery.data]);
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return q
      ? tools.filter(
          (t) =>
            t.name.toLowerCase().includes(q) ||
            t.tool_server.name.toLowerCase().includes(q) ||
            t.tool_server.endpoint_url.toLowerCase().includes(q),
        )
      : tools;
  }, [tools, search]);

  const columns = useMemo(
    () =>
      buildColumns(canManage, async () => {
        await Promise.all([
          queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolLists }),
          queryClient.invalidateQueries({
            queryKey: agentRegistryKeys.toolCatalog,
          }),
          queryClient.invalidateQueries({
            queryKey: agentRegistryKeys.toolServers,
          }),
        ]);
      }, filters.isAdmin ? filters.institutionName : undefined),
    [canManage, queryClient, filters.isAdmin, filters.institutionName],
  );

  const loadError = toolsQuery.isError
    ? parseAgenticError(toolsQuery.error, "Could not load tools.")
    : null;

  return (
    <Box display="flex" flexDirection="column" minH={0} flex={1}>
      <DataTable
        layout="admin"
        fillHeight
        items={filtered}
        columns={columns}
        getRowKey={(t) => t.id}
        onRowClick={setSelected}
        rowAriaLabel={(t) => `Open versions of ${t.name}`}
        showRowChevron
        isLoading={toolsQuery.isLoading}
        loadingMessage="Loading tools..."
        emptyMessage={
          owner === "shared"
            ? "No platform or shared tools yet."
            : "No tools yet. Register a server to discover its tools."
        }
        emptyContent={
          loadError ? (
            <Alert status="error" borderRadius="md">
              <AlertIcon />
              <AlertDescription flex="1">{loadError.message}</AlertDescription>
              <Button size="sm" onClick={() => void toolsQuery.refetch()}>
                Retry
              </Button>
            </Alert>
          ) : undefined
        }
        noResultsMessage="No tools match your search."
        unfilteredCount={tools.length}
        hasActiveFilters={search.trim() !== "" || filters.isFiltered}
        onClearFilters={() => {
          setSearch("");
          filters.reset();
        }}
        paginate="client"
        paginationPosition="bottom"
        pageSizeOptions={DEFAULT_PAGE_SIZE_OPTIONS}
        search={{
          label: "Search",
          value: search,
          onChange: setSearch,
          placeholder: "Search by name, server or endpoint",
          fields: ["name"],
          width: { base: "full", sm: "260px" },
        }}
        filterDefs={filters.filterDefs}
        filterToolbarRightContent={
          toolsQuery.data?.truncated ? <ListCutNotice count={tools.length} what="tools" /> : undefined
        }
        autoColumnSort
      />
      <ToolVersionsDrawer
        tool={
          selected
            ? {
                id: selected.id,
                tenant_id: selected.tenant_id,
                tool_server_id: selected.tool_server.id,
                name: selected.name,
                status: selected.status,
                visibility: selected.visibility,
                latest_published_version: selected.latest_published_version,
              }
            : null
        }
        serverId={selected?.tool_server.id ?? ""}
        canPublish={canManage && (selected?.owned ?? false)}
        onClose={() => setSelected(null)}
      />
    </Box>
  );
}
