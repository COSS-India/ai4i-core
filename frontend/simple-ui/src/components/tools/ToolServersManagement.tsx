import { Alert, AlertDescription, AlertIcon, Box, Button, Text } from "@chakra-ui/react";
import { useQuery } from "@tanstack/react-query";
import { useRouter } from "next/router";
import React, { useMemo, useState } from "react";
import DataTable, { DEFAULT_PAGE_SIZE_OPTIONS, type DataTableColumn } from "../common/table";
import CreateButton from "../common/CreateButton";
import ManagementPageHeader from "../common/ManagementPageHeader";
import { SOURCE_TYPE_LABELS, StatusBadge } from "../agentic/agenticDisplay";
import RegisterToolServerDrawer from "./RegisterToolServerDrawer";
import { agentRegistryKeys, listToolServers, type ToolServerListItem } from "../../services/agentRegistryService";
import { parseAgenticError } from "../../utils/agenticErrors";
import { EMPTY_VALUE } from "../../utils/valueFormatters";

const COLUMNS: DataTableColumn<ToolServerListItem>[] = [
  {
    id: "name",
    header: "Name",
    grow: 3,
    sortable: true,
    sortAccessor: (s) => s.name,
    cell: (s) => (
      <Text fontSize="sm" fontWeight="medium" isTruncated>
        {s.name}
      </Text>
    ),
  },
  {
    id: "type",
    header: "Type",
    grow: 1,
    cell: (s) => <Text fontSize="sm">{SOURCE_TYPE_LABELS[s.source_type] ?? s.source_type}</Text>,
  },
  {
    id: "endpoint",
    header: "Endpoint",
    grow: 4,
    cell: (s) => (
      <Text fontSize="sm" fontFamily="mono" isTruncated title={s.endpoint_url ?? undefined}>
        {s.endpoint_url ?? EMPTY_VALUE}
      </Text>
    ),
  },
  {
    id: "status",
    header: "Status",
    grow: 1,
    cell: (s) => <StatusBadge status={s.status} />,
  },
  {
    id: "tools",
    header: "Tools",
    grow: 1,
    align: "right",
    sortable: true,
    sortAccessor: (s) => s.tool_count,
    cell: (s) => (
      <Text fontSize="sm">
        {s.tool_count}
        {s.blocked_count > 0 ? (
          <Text as="span" color="red.600">{` (${s.blocked_count} blocked)`}</Text>
        ) : null}
      </Text>
    ),
  },
  {
    id: "protocol",
    header: "Protocol",
    grow: 1,
    cell: (s) => <Text fontSize="sm">{s.protocol_version ?? EMPTY_VALUE}</Text>,
  },
];

type ToolServersManagementProps = { canManage: boolean };

export default function ToolServersManagement({ canManage }: Readonly<ToolServersManagementProps>) {
  const router = useRouter();
  const [search, setSearch] = useState("");
  const [isRegisterOpen, setRegisterOpen] = useState(false);

  const serversQuery = useQuery({
    queryKey: agentRegistryKeys.toolServers,
    queryFn: listToolServers,
    staleTime: 30 * 1000,
  });
  const servers = useMemo(() => serversQuery.data ?? [], [serversQuery.data]);
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return q ? servers.filter((s) => s.name.toLowerCase().includes(q)) : servers;
  }, [servers, search]);

  const loadError = serversQuery.isError
    ? parseAgenticError(serversQuery.error, "Could not load tool servers.")
    : null;

  return (
    <Box display="flex" flexDirection="column" minH={0}>
      <ManagementPageHeader
        crumbs={false}
        title="Tools"
        description="Register MCP and OpenAPI servers, review the tools they expose, and publish the versions agents can call."
        actions={
          canManage ? (
            <CreateButton onClick={() => setRegisterOpen(true)}>Register server</CreateButton>
          ) : undefined
        }
      />
      <DataTable
        layout="admin"
        fillHeight
        items={filtered}
        columns={COLUMNS}
        getRowKey={(s) => s.id}
        onRowClick={(s) => void router.push(`/tools/${s.id}`)}
        rowAriaLabel={(s) => `Open tool server ${s.name}`}
        showRowChevron
        isLoading={serversQuery.isLoading}
        loadingMessage="Loading tool servers..."
        emptyMessage={
          canManage
            ? "No tool servers yet. Register one to discover its tools."
            : "No tool servers yet."
        }
        emptyContent={
          loadError ? (
            <Alert status="error" borderRadius="md">
              <AlertIcon />
              <AlertDescription flex="1">{loadError.message}</AlertDescription>
              <Button size="sm" onClick={() => void serversQuery.refetch()}>
                Retry
              </Button>
            </Alert>
          ) : undefined
        }
        noResultsMessage="No tool servers match your search."
        unfilteredCount={servers.length}
        hasActiveFilters={search.trim() !== ""}
        onClearFilters={() => setSearch("")}
        paginate="client"
        paginationPosition="bottom"
        pageSizeOptions={DEFAULT_PAGE_SIZE_OPTIONS}
        search={{
          label: "Search",
          value: search,
          onChange: setSearch,
          placeholder: "Search by name",
          fields: ["name"],
          width: { base: "full", sm: "240px" },
        }}
        autoColumnSort
      />
      {canManage ? (
        <RegisterToolServerDrawer
          isOpen={isRegisterOpen}
          onClose={() => setRegisterOpen(false)}
          onCreated={(server) => void router.push(`/tools/${server.id}`)}
        />
      ) : null}
    </Box>
  );
}
