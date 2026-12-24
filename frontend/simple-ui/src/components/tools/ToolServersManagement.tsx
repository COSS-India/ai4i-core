import { Box, Tab, TabList, TabPanel, TabPanels, Tabs, Text } from "@chakra-ui/react";
import { useQuery } from "@tanstack/react-query";
import { useRouter } from "next/router";
import React, { useMemo, useState } from "react";
import DataTable, { DEFAULT_PAGE_SIZE_OPTIONS, type DataTableColumn } from "../common/table";
import CreateButton from "../common/CreateButton";
import ManagementPageHeader from "../common/ManagementPageHeader";
import { ListCutNotice, SOURCE_TYPE_LABELS, StatusBadge } from "../agentic/agenticDisplay";
import LoadErrorAlert from "../agentic/LoadErrorAlert";
import RegisterToolServerDrawer from "./RegisterToolServerDrawer";
import ToolCatalog from "./ToolCatalog";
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
      <Text fontSize="sm" title={`${s.published_count} published, ${s.draft_count} to review`}>
        {s.tool_count}
        {s.draft_count > 0 ? (
          <Text as="span" color="orange.600">{` (${s.draft_count} to review)`}</Text>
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

const TABS = ["tools", "servers"] as const;

/** Fills the page height inside the tabs, as the tables expect (see DataTable `fillHeight`). */
const FILL = { display: "flex", flexDirection: "column", minH: 0, flex: 1 } as const;

type ToolServersManagementProps = {
  /** tools.write: register servers, edit and test tools. */
  canManage: boolean;
  /** tools.publish: review tools, share servers. */
  canPublish: boolean;
};

export default function ToolServersManagement({ canManage, canPublish }: Readonly<ToolServersManagementProps>) {
  const router = useRouter();
  const [search, setSearch] = useState("");
  const [isRegisterOpen, setRegisterOpen] = useState(false);
  const tabParam = typeof router.query.tab === "string" ? router.query.tab : "";
  const tabIndex = Math.max(0, (TABS as readonly string[]).indexOf(tabParam));
  const setTab = (index: number) => {
    void router.replace({ pathname: router.pathname, query: { ...router.query, tab: TABS[index] } }, undefined, {
      shallow: true,
    });
  };

  const serversQuery = useQuery({
    queryKey: agentRegistryKeys.toolServers,
    queryFn: listToolServers,
    staleTime: 30 * 1000,
  });
  const servers = useMemo(() => serversQuery.data?.items ?? [], [serversQuery.data]);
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
        description="Find the tools your institution can use, including the ones other institutions share. Register MCP and OpenAPI servers and Python scripts, test and publish the tools agents can call, and choose which tools to share."
        actions={
          canManage ? (
            <CreateButton onClick={() => setRegisterOpen(true)}>Register server</CreateButton>
          ) : undefined
        }
      />
      <Tabs colorScheme="blue" isLazy index={tabIndex} onChange={setTab} {...FILL}>
        <TabList>
          <Tab fontWeight="semibold">Tools</Tab>
          <Tab fontWeight="semibold">Servers</Tab>
        </TabList>
        <TabPanels {...FILL}>
          <TabPanel px={0} pt={4} {...FILL}>
            <ToolCatalog canManage={canManage} canPublish={canPublish} />
          </TabPanel>
          <TabPanel px={0} pt={4} {...FILL}>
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
                  <LoadErrorAlert error={loadError} onRetry={() => void serversQuery.refetch()} />
                ) : undefined
              }
              noResultsMessage="No tool servers match your search."
              filterToolbarRightContent={
                serversQuery.data?.truncated ? <ListCutNotice count={servers.length} what="tool servers" /> : undefined
              }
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
          </TabPanel>
        </TabPanels>
      </Tabs>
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
