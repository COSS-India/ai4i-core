import {
  Alert,
  AlertDescription,
  AlertIcon,
  AlertTitle,
  Box,
  Button,
  Center,
  HStack,
  Link,
  ListItem,
  SimpleGrid,
  Text,
  UnorderedList,
  VStack,
} from "@chakra-ui/react";
import { RepeatIcon } from "@chakra-ui/icons";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import NextLink from "next/link";
import React, { useState } from "react";
import ConfirmDialog from "../common/ConfirmDialog";
import LoadingSpinner from "../common/LoadingSpinner";
import ManagementPageHeader from "../common/ManagementPageHeader";
import ReadOnlyField from "../common/ReadOnlyField";
import DataTable, { type DataTableColumn } from "../common/table";
import { buildManageCrumbs } from "../common/PageBreadcrumb";
import ApiErrorAlert, { NotFoundAlert } from "../agentic/ApiErrorAlert";
import { SideEffectBadge, SOURCE_TYPE_LABELS, StatusBadge, ToolState } from "../agentic/agenticDisplay";
import VisibilityControl, { VisibilityBadge } from "../agentic/VisibilityControl";
import ServerKeyControl from "./ServerKeyControl";
import ToolDrawer from "./ToolDrawer";
import {
  agentRegistryKeys,
  getToolServer,
  refreshToolServer,
  updateToolServer,
  type RefreshData,
  type ToolItem,
  type ToolServerStatus,
} from "../../services/agentRegistryService";
import { parseAgenticError, type AgenticApiError } from "../../utils/agenticErrors";
import { showError } from "../../utils/errorHandler";
import { showToast } from "../../utils/toast";
import { EMPTY_VALUE, fmtDate } from "../../utils/valueFormatters";
import { INSTITUTION } from "../../config/constants";

const CHANGE_LABEL: Record<string, string> = {
  added: "added as a draft",
  changed: "changed upstream: back to draft, not called until it is reviewed again",
  removed: "no longer on the server: not called until it is listed again",
  restored: "on the server again: it runs again",
};

/** The agents a refresh stopped, and what makes them run again. */
function StoppedAgents({ result }: Readonly<{ result: RefreshData }>) {
  const { stopped_agents: agents, other_stopped_agents: others } = result;
  if (agents.length === 0 && others === 0) return null;
  const changes = new Set(agents.flatMap((a) => a.tools.map((t) => t.change)));
  return (
    <Box mt={3}>
      <Text fontSize="sm" fontWeight="semibold">
        {agents.length > 0
          ? `${agents.length} agent(s) stopped running. Their runs are refused until these tools can be called again:`
          : "Agents of other institutions stopped running."}
      </Text>
      {agents.length > 0 ? (
        <UnorderedList mt={1}>
          {agents.map((a) => (
            <ListItem key={a.agent_id}>
              <Link as={NextLink} href={`/agents/${a.agent_id}`} fontWeight="medium" textDecoration="underline">
                {a.name}
              </Link>
              {": "}
              {a.tools.map((t) => `${t.name} (${t.change})`).join(", ")}
            </ListItem>
          ))}
        </UnorderedList>
      ) : null}
      {others > 0 ? (
        <Text fontSize="sm" mt={1}>
          {`${others} agent(s) of other ${INSTITUTION.toLowerCase()}s also use these tools and stopped running.`}
        </Text>
      ) : null}
      <Text fontSize="sm" fontWeight="semibold" mt={2}>
        To make them run again:
      </Text>
      <UnorderedList mt={1}>
        {changes.has("changed") || agents.length === 0 ? (
          <ListItem>
            Changed tool: open it, test it, then approve and publish it again. The agents run again on their own; they
            need no change.
          </ListItem>
        ) : null}
        {changes.has("removed") || agents.length === 0 ? (
          <ListItem>
            Removed tool: put it back on the MCP server and refresh, or publish a new version of the agent without it.
          </ListItem>
        ) : null}
      </UnorderedList>
    </Box>
  );
}

function RefreshResult({ result, onDismiss }: Readonly<{ result: RefreshData; onDismiss: () => void }>) {
  const nothing = result.changes.length === 0;
  const stopped = result.stopped_agents.length > 0 || result.other_stopped_agents > 0;
  let status: "error" | "info" | "warning" = "warning";
  if (stopped) status = "error";
  else if (nothing) status = "info";
  return (
    <Alert status={status} borderRadius="md" alignItems="flex-start" mb={4}>
      <AlertIcon mt={0.5} />
      <Box flex="1">
        <AlertTitle fontSize="sm">
          {nothing ? "No changes upstream." : `${result.changes.length} tool(s) changed. Test and review them.`}
        </AlertTitle>
        {nothing ? null : (
          <AlertDescription fontSize="sm" display="block" mt={1}>
            <UnorderedList>
              {result.changes.map((c) => (
                <ListItem key={c.tool_id}>
                  {c.name}: {CHANGE_LABEL[c.change] ?? c.change}
                </ListItem>
              ))}
            </UnorderedList>
            <StoppedAgents result={result} />
          </AlertDescription>
        )}
      </Box>
      <Button size="xs" variant="ghost" onClick={onDismiss}>
        Dismiss
      </Button>
    </Alert>
  );
}

type StatusChange = { status: ToolServerStatus; label: string; body: string; colorScheme: string };

const SUSPEND: StatusChange = {
  status: "suspended",
  label: "Suspend",
  body: "Every call to this server's tools fails until you activate it again. Running agents get a tool error.",
  colorScheme: "orange",
};
const ACTIVATE: StatusChange = {
  status: "active",
  label: "Activate",
  body: "Agents bound to this server's published tools can call them again.",
  colorScheme: "green",
};

/** The status change offered for each server status; a retired server offers none. */
const STATUS_ACTIONS: Partial<Record<ToolServerStatus, StatusChange>> = {
  active: SUSPEND,
  suspended: ACTIVATE,
};

const TOOL_COLUMNS: DataTableColumn<ToolItem>[] = [
  {
    id: "name",
    header: "Name",
    grow: 3,
    sortable: true,
    sortAccessor: (t) => t.name,
    cell: (t) => (
      <Text fontSize="sm" fontWeight="medium" fontFamily="mono">
        {t.name}
      </Text>
    ),
  },
  {
    id: "status",
    header: "Status",
    // Fits the status badge and "Unavailable" without cutting them.
    width: "180px",
    truncate: false,
    sortable: true,
    sortAccessor: (t) => t.status,
    cell: (t) => <ToolState status={t.status} removed={!!t.removed_at} />,
  },
  { id: "effect", header: "Side effect", grow: 1, truncate: false, cell: (t) => <SideEffectBadge sideEffect={t.side_effect} /> },
  {
    id: "schema",
    header: "Output schema",
    grow: 1,
    cell: (t) => <Text fontSize="sm">{t.has_output_schema ? "Set" : "Missing"}</Text>,
  },
  {
    id: "published",
    header: "Published",
    grow: 2,
    cell: (t) => <Text fontSize="sm">{fmtDate(t.published_at)}</Text>,
  },
];

type ToolServerDetailProps = {
  serverId: string;
  /** tools.write: change the server, store keys, edit and test its tools. */
  canManage: boolean;
  /** tools.publish: share the server and its key, review its tools. */
  canPublish: boolean;
  isPlatformAdmin: boolean;
};

export default function ToolServerDetail({ serverId, canManage, canPublish, isPlatformAdmin }: Readonly<ToolServerDetailProps>) {
  const queryClient = useQueryClient();
  const [selectedTool, setSelectedTool] = useState<string | null>(null);
  const [refreshResult, setRefreshResult] = useState<RefreshData | null>(null);
  const [refreshError, setRefreshError] = useState<AgenticApiError | null>(null);
  const [isRefreshing, setRefreshing] = useState(false);
  const [statusChange, setStatusChange] = useState<StatusChange | null>(null);
  const [isUpdatingStatus, setUpdatingStatus] = useState(false);

  const serverQuery = useQuery({
    queryKey: agentRegistryKeys.toolServer(serverId),
    queryFn: () => getToolServer(serverId),
  });
  const server = serverQuery.data;

  const handleRefresh = async () => {
    setRefreshing(true);
    setRefreshError(null);
    setRefreshResult(null);
    try {
      const result = await refreshToolServer(serverId);
      queryClient.setQueryData(agentRegistryKeys.toolServer(serverId), result.server);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolServers }),
        queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolLists }),
        queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolDetails }),
      ]);
      setRefreshResult(result);
    } catch (error) {
      setRefreshError(parseAgenticError(error, "Could not refresh the server."));
    } finally {
      setRefreshing(false);
    }
  };

  const confirmStatusChange = async () => {
    if (!statusChange) return;
    setUpdatingStatus(true);
    try {
      const updated = await updateToolServer(serverId, { status: statusChange.status });
      await invalidateServer();
      showToast({ type: "success", message: `Tool server '${updated.name}' is ${updated.status}.` });
      setStatusChange(null);
    } catch (error) {
      showError(error);
    } finally {
      setUpdatingStatus(false);
    }
  };

  async function invalidateServer() {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolServer(serverId) }),
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolServers }),
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolLists }),
    ]);
  }

  const crumbs = buildManageCrumbs({ label: "Tools", href: "/tools" }, server?.name ?? "Tool server");

  if (serverQuery.isLoading) {
    return (
      <Center h="300px">
        <LoadingSpinner size="lg" label="Loading tool server..." />
      </Center>
    );
  }

  if (serverQuery.isError || !server) {
    const error = parseAgenticError(serverQuery.error, "Could not load this tool server.");
    return (
      <Box>
        <ManagementPageHeader title="Tool server" crumbs={crumbs} />
        {error.status === 404 ? (
          <NotFoundAlert message="This tool server doesn't exist, or belongs to another institution." />
        ) : (
          <ApiErrorAlert error={error} title="Could not load the tool server" />
        )}
      </Box>
    );
  }

  const statusAction = STATUS_ACTIONS[server.status] ?? null;
  const isRetired = server.status === "retired";
  // Only the owning institution changes a server (even the adopter admin can't change
  // another institution's); a platform-wide one only the adopter admin.
  const mayChange = !isRetired && (server.owned || (server.tenant_id === null && isPlatformAdmin));
  const canEdit = canManage && mayChange;
  const canShare = canPublish && mayChange;

  return (
    <Box>
      <ManagementPageHeader
        title={server.name}
        description={server.endpoint_url ?? undefined}
        crumbs={crumbs}
        actions={
          canEdit ? (
            <HStack spacing={2}>
              <Button
                size="sm"
                variant="outline"
                leftIcon={<RepeatIcon />}
                onClick={() => void handleRefresh()}
                isLoading={isRefreshing}
                loadingText="Refreshing..."
              >
                Refresh
              </Button>
              {statusAction ? (
                <Button
                  size="sm"
                  variant="outline"
                  colorScheme={statusAction.colorScheme}
                  onClick={() => setStatusChange(statusAction)}
                >
                  {statusAction.label}
                </Button>
              ) : null}
            </HStack>
          ) : undefined
        }
      />
      <VStack align="stretch" spacing={6}>
        <SimpleGrid columns={{ base: 1, sm: 2, lg: 4 }} spacing={4}>
          <ReadOnlyField label="Status">
            <StatusBadge status={server.status} />
          </ReadOnlyField>
          <ReadOnlyField label="Type">{SOURCE_TYPE_LABELS[server.source_type] ?? server.source_type}</ReadOnlyField>
          <ReadOnlyField label="Version">{`v${server.version}`}</ReadOnlyField>
          <ReadOnlyField label="Protocol">{server.protocol_version ?? EMPTY_VALUE}</ReadOnlyField>
          <ReadOnlyField label="Visibility">
            {server.tenant_id === null || !server.owned ? (
              <VisibilityBadge visibility={server.tenant_id === null ? "public" : server.visibility} />
            ) : (
              <VisibilityControl
                target="toolServer"
                id={server.id}
                name={server.name}
                visibility={server.visibility}
                canChange={canShare}
                onChanged={invalidateServer}
              />
            )}
          </ReadOnlyField>
          <ReadOnlyField label="API key">
            <ServerKeyControl
              server={server}
              canManage={canManage && !isRetired}
              canShare={canPublish && !isRetired}
              isPlatformAdmin={isPlatformAdmin}
              onChanged={invalidateServer}
            />
          </ReadOnlyField>
          <ReadOnlyField label="Registered">{fmtDate(server.created_at)}</ReadOnlyField>
        </SimpleGrid>
        {server.python_code ? (
          <ReadOnlyField label="Python script">
            <Box
              as="pre"
              fontFamily="mono"
              fontSize="xs"
              whiteSpace="pre"
              overflow="auto"
              maxH="24rem"
              p={3}
              borderWidth="1px"
              borderColor="ink.200"
              borderRadius="md"
              bg="ink.50"
            >
              {server.python_code}
            </Box>
          </ReadOnlyField>
        ) : null}
        {server.owned ? null : (
          <Text fontSize="sm" color="ink.500">
            {server.tenant_id === null
              ? `Platform-global server, available to every ${INSTITUTION.toLowerCase()}.`
              : `Shared by another ${INSTITUTION.toLowerCase()}: only its published tools are listed.`}
          </Text>
        )}
        <Box>
          {refreshError ? (
            <Box mb={4}>
              <ApiErrorAlert error={refreshError} title="Refresh failed" />
            </Box>
          ) : null}
          {refreshResult ? (
            <RefreshResult result={refreshResult} onDismiss={() => setRefreshResult(null)} />
          ) : null}
          <DataTable
            layout="admin"
            items={server.tools}
            columns={TOOL_COLUMNS}
            getRowKey={(t) => t.id}
            onRowClick={(t) => setSelectedTool(t.id)}
            rowAriaLabel={(t) => `Open ${t.name}`}
            showRowChevron
            emptyMessage="This server exposes no tools."
            paginate={false}
            autoColumnSort
          />
        </Box>
      </VStack>
      <ToolDrawer
        toolId={selectedTool}
        canEdit={canEdit}
        canPublish={canShare}
        onClose={() => setSelectedTool(null)}
        onChanged={invalidateServer}
      />
      <ConfirmDialog
        isOpen={statusChange !== null}
        onClose={() => setStatusChange(null)}
        onConfirm={() => void confirmStatusChange()}
        title={`${statusChange?.label ?? ""} ${server.name}?`}
        body={statusChange?.body ?? ""}
        confirmLabel={statusChange?.label}
        confirmColorScheme={statusChange?.colorScheme}
        isConfirmLoading={isUpdatingStatus}
      />
    </Box>
  );
}
