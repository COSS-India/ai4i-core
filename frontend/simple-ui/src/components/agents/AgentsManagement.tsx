import { Alert, AlertDescription, AlertIcon, Box, Button, Text } from "@chakra-ui/react";
import { useQuery } from "@tanstack/react-query";
import { useRouter } from "next/router";
import React, { useMemo, useState } from "react";
import DataTable, { DEFAULT_PAGE_SIZE_OPTIONS, type DataTableColumn } from "../common/table";
import CreateButton from "../common/CreateButton";
import ManagementPageHeader from "../common/ManagementPageHeader";
import { ListCutNotice, StatusBadge } from "../agentic/agenticDisplay";
import { OwnerCell, VisibilityBadge } from "../agentic/VisibilityControl";
import { useRegistryFilters } from "../agentic/useRegistryFilters";
import AgentVersionDrawer, { type AgentVersionDrawerTarget } from "./AgentVersionDrawer";
import {
  agentRegistryKeys,
  listAgents,
  type AgentListItem,
} from "../../services/agentRegistryService";
import { useLlmServices } from "../../hooks/useAgentRegistry";
import { parseAgenticError } from "../../utils/agenticErrors";
import { EMPTY_VALUE, fmtDate } from "../../utils/valueFormatters";

/** Built outside the component so the cell renderers are not recreated as nested components. */
function buildAgentColumns(
  nameById: ReadonlyMap<string, string>,
  institutionName: ((tenantId: number | null) => string) | undefined,
): DataTableColumn<AgentListItem>[] {
  return [
    {
      id: "name",
      header: "Name",
      grow: 3,
      sortable: true,
      sortAccessor: (a) => a.name,
      cell: (a) => (
        <Text fontSize="sm" fontWeight="medium" isTruncated>
          {a.name}
        </Text>
      ),
    },
    { id: "status", header: "Status", grow: 1, cell: (a) => <StatusBadge status={a.status} /> },
    {
      id: "owner",
      header: "Owner",
      grow: 1,
      truncate: false,
      cell: (a) => <OwnerCell owned={a.owned} tenantId={a.tenant_id} institutionName={institutionName} />,
    },
    {
      id: "visibility",
      header: "Visibility",
      grow: 1,
      truncate: false,
      // Another institution's agent is shared by definition, except in the adopter admin's view.
      cell: (a) => <VisibilityBadge visibility={a.visibility} />,
    },
    {
      id: "latest",
      header: "Latest published",
      grow: 1,
      sortable: true,
      sortAccessor: (a) => a.latest_published_version ?? 0,
      cell: (a) => (
        <Text fontSize="sm" color={a.latest_published_version === null ? "ink.400" : undefined}>
          {a.latest_published_version === null ? "None" : `v${a.latest_published_version}`}
        </Text>
      ),
    },
    {
      id: "model",
      header: "Model",
      grow: 3,
      cell: (a) =>
        a.model_service_id ? (
          <Text fontSize="sm" isTruncated title={a.model_service_id}>
            {nameById.get(a.model_service_id) ?? a.model_service_id}
          </Text>
        ) : (
          <Text fontSize="sm" color="ink.400">
            {EMPTY_VALUE}
          </Text>
        ),
    },
    {
      id: "updated",
      header: "Updated",
      grow: 2,
      sortable: true,
      sortAccessor: (a) => a.updated_at,
      cell: (a) => <Text fontSize="sm">{fmtDate(a.updated_at)}</Text>,
    },
  ];
}

const OWNER_LABELS = {
  all: "All agents",
  mine: "My agents",
  shared: "Shared with us",
};

type AgentsManagementProps = { canManage: boolean };

export default function AgentsManagement({ canManage }: Readonly<AgentsManagementProps>) {
  const router = useRouter();
  const [search, setSearch] = useState("");
  const filters = useRegistryFilters(OWNER_LABELS);
  const { owner, tenantId } = filters;
  const [drawer, setDrawer] = useState<AgentVersionDrawerTarget | null>(null);
  const { nameById } = useLlmServices();

  const agentsQuery = useQuery({
    queryKey: agentRegistryKeys.agentList(owner, tenantId),
    queryFn: () => listAgents(owner, tenantId),
    staleTime: 30 * 1000,
  });
  const agents = useMemo(() => agentsQuery.data?.items ?? [], [agentsQuery.data]);
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return q ? agents.filter((a) => a.name.toLowerCase().includes(q)) : agents;
  }, [agents, search]);

  const institutionName = filters.isAdmin ? filters.institutionName : undefined;
  const columns = useMemo(() => buildAgentColumns(nameById, institutionName), [nameById, institutionName]);

  const loadError = agentsQuery.isError ? parseAgenticError(agentsQuery.error, "Could not load agents.") : null;

  return (
    <Box display="flex" flexDirection="column" minH={0}>
      <ManagementPageHeader
        crumbs={false}
        title="Agents"
        description="Define agents from instructions, a tool-capable model and published tools, then publish and run them. Agents other institutions share are listed too."
        actions={canManage ? <CreateButton onClick={() => setDrawer({ mode: "create" })}>Create agent</CreateButton> : undefined}
      />
      <DataTable
        layout="admin"
        fillHeight
        items={filtered}
        columns={columns}
        getRowKey={(a) => a.id}
        onRowClick={(a) => void router.push(`/agents/${a.id}`)}
        rowAriaLabel={(a) => `Open agent ${a.name}`}
        showRowChevron
        isLoading={agentsQuery.isLoading}
        loadingMessage="Loading agents..."
        emptyMessage={
          owner === "shared"
            ? "No other institution shares an agent yet."
            : canManage
              ? "No agents yet. Create one to get started."
              : "No agents yet."
        }
        emptyContent={
          loadError ? (
            <Alert status="error" borderRadius="md">
              <AlertIcon />
              <AlertDescription flex="1">{loadError.message}</AlertDescription>
              <Button size="sm" onClick={() => void agentsQuery.refetch()}>
                Retry
              </Button>
            </Alert>
          ) : undefined
        }
        noResultsMessage="No agents match your search."
        unfilteredCount={agents.length}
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
          placeholder: "Search by name",
          fields: ["name"],
          width: { base: "full", sm: "240px" },
        }}
        filterDefs={filters.filterDefs}
        filterToolbarRightContent={
          agentsQuery.data?.truncated ? <ListCutNotice count={agents.length} what="agents" /> : undefined
        }
        autoColumnSort
      />
      {canManage ? (
        <AgentVersionDrawer
          target={drawer}
          onClose={() => setDrawer(null)}
          onCreated={(agent) => void router.push(`/agents/${agent.id}`)}
        />
      ) : null}
    </Box>
  );
}
