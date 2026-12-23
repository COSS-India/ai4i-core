import {
  Badge,
  Box,
  HStack,
  Text,
  Tooltip,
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
  ToolState,
} from "../agentic/agenticDisplay";
import { OwnerCell, VisibilityBadge } from "../agentic/VisibilityControl";
import { useRegistryFilters } from "../agentic/useRegistryFilters";
import LoadErrorAlert from "../agentic/LoadErrorAlert";
import ToolDrawer from "./ToolDrawer";
import {
  agentRegistryKeys,
  listTools,
  type ToolCatalogItem,
} from "../../services/agentRegistryService";
import { parseAgenticError } from "../../utils/agenticErrors";
import { EMPTY_VALUE, fmtDate } from "../../utils/valueFormatters";

const OWNER_LABELS = {
  all: "All tools",
  mine: "My tools",
  shared: "Platform and shared",
} as const;

/** Built outside the component so the cell renderers are not recreated as nested components. */
function buildColumns(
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
          title={t.description || undefined}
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
          title={t.tool_server.endpoint_url ?? undefined}
        >
          {t.tool_server.endpoint_url ?? EMPTY_VALUE}
        </Text>
      ),
    },
    {
      id: "side_effect",
      header: "Effect",
      grow: 1,
      truncate: false,
      cell: (t) => <SideEffectBadge sideEffect={t.side_effect} />,
    },
    {
      id: "status",
      header: "Status",
      // Fits two stacked badges (the tool's status and "Server suspended") without cutting them.
      width: "180px",
      truncate: false,
      cell: (t) => (
        <HStack spacing={1} flexWrap="wrap" rowGap={1}>
          <ToolState status={t.status} removed={!!t.removed_at} />
          {t.tool_server.status === "active" ? null : (
            <Tooltip label={`Its server is ${t.tool_server.status}: the tool can't be called.`} hasArrow placement="top">
              <Badge colorScheme="orange" fontSize="xs" px={2} py={0.5} borderRadius="md">
                Server {t.tool_server.status}
              </Badge>
            </Tooltip>
          )}
        </HStack>
      ),
    },
    {
      id: "published",
      header: "Published",
      grow: 1,
      sortable: true,
      sortAccessor: (t) => t.published_at ?? "",
      cell: (t) => (
        <Text fontSize="sm" color={t.published_at ? undefined : "ink.400"}>
          {t.published_at ? fmtDate(t.published_at) : EMPTY_VALUE}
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
      header: "Server",
      grow: 1,
      truncate: false,
      // Sharing is set on the server; a platform-wide server is visible to everyone.
      cell: (t) => (t.tenant_id === null ? null : <VisibilityBadge visibility={t.tool_server.visibility} />),
    },
  ];
}

type ToolCatalogProps = { canManage: boolean; canPublish: boolean };

/**
 * Every tool the institution can use, across servers: its own (any status),
 * platform-wide ones and the published ones other institutions share. Rows
 * open the tool: its definition, tests and review.
 */
export default function ToolCatalog({ canManage, canPublish }: Readonly<ToolCatalogProps>) {
  const queryClient = useQueryClient();
  const [search, setSearch] = useState("");
  const filters = useRegistryFilters(OWNER_LABELS);
  const { owner, tenantId } = filters;
  const [selected, setSelected] = useState<ToolCatalogItem | null>(null);
  // Its own institution's tool, or a platform-wide one for the adopter admin.
  const mayChangeSelected =
    selected !== null && (selected.owned || (selected.tenant_id === null && filters.isAdmin));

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
            (t.tool_server.endpoint_url ?? "").toLowerCase().includes(q),
        )
      : tools;
  }, [tools, search]);

  const columns = useMemo(
    () => buildColumns(filters.isAdmin ? filters.institutionName : undefined),
    [filters.isAdmin, filters.institutionName],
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
        rowAriaLabel={(t) => `Open ${t.name}`}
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
            <LoadErrorAlert error={loadError} onRetry={() => void toolsQuery.refetch()} />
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
      <ToolDrawer
        toolId={selected?.id ?? null}
        canEdit={canManage && mayChangeSelected}
        canPublish={canPublish && mayChangeSelected}
        onClose={() => setSelected(null)}
        onChanged={async () => {
          await Promise.all([
            queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolLists }),
            queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolServers }),
          ]);
        }}
      />
    </Box>
  );
}
