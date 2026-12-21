import {
  Alert,
  AlertDescription,
  AlertIcon,
  AlertTitle,
  Box,
  Button,
  Center,
  HStack,
  ListItem,
  SimpleGrid,
  Text,
  UnorderedList,
  VStack,
} from "@chakra-ui/react";
import { RepeatIcon } from "@chakra-ui/icons";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import React, { useState } from "react";
import ConfirmDialog from "../common/ConfirmDialog";
import LoadingSpinner from "../common/LoadingSpinner";
import ManagementPageHeader from "../common/ManagementPageHeader";
import ReadOnlyField from "../common/ReadOnlyField";
import DataTable, { type DataTableColumn } from "../common/table";
import { buildManageCrumbs } from "../common/PageBreadcrumb";
import ApiErrorAlert, { NotFoundAlert } from "../agentic/ApiErrorAlert";
import { SOURCE_TYPE_LABELS, StatusBadge, ToolStatusBadge } from "../agentic/agenticDisplay";
import VisibilityControl, { NOT_PUBLISHED_BLOCKS_SHARING, OwnerBadge } from "../agentic/VisibilityControl";
import ToolVersionsDrawer from "./ToolVersionsDrawer";
import {
  agentRegistryKeys,
  getToolServer,
  refreshToolServer,
  updateToolServerStatus,
  type RefreshData,
  type ToolItem,
  type ToolServerDetail as ToolServerDetailData,
  type ToolServerStatus,
} from "../../services/agentRegistryService";
import { parseAgenticError, type AgenticApiError } from "../../utils/agenticErrors";
import { showError } from "../../utils/errorHandler";
import { showToast } from "../../utils/toast";
import { EMPTY_VALUE, fmtDate } from "../../utils/valueFormatters";
import { INSTITUTION } from "../../config/constants";

const BLOCK_REASON: Record<string, string> = {
  definition_changed: "definition changed upstream",
  removed_upstream: "removed upstream",
};

function refreshAlertStatus(result: RefreshData): "warning" | "info" | "success" {
  if (result.blocked.length > 0) return "warning";
  return result.new_versions.length === 0 ? "info" : "success";
}

function RefreshResult({ result, onDismiss }: Readonly<{ result: RefreshData; onDismiss: () => void }>) {
  const nothing = result.new_versions.length === 0 && result.blocked.length === 0;
  return (
    <Alert
      status={refreshAlertStatus(result)}
      borderRadius="md"
      alignItems="flex-start"
      mb={4}
    >
      <AlertIcon mt={0.5} />
      <Box flex="1">
        <AlertTitle fontSize="sm">
          {nothing
            ? "No changes upstream."
            : `${result.new_versions.length} new draft version(s), ${result.blocked.length} tool(s) blocked.`}
        </AlertTitle>
        {result.new_versions.length > 0 ? (
          <AlertDescription fontSize="sm" display="block" mt={1}>
            New drafts to review:
            <UnorderedList>
              {result.new_versions.map((v) => (
                <ListItem key={`${v.tool_id}-${v.version}`}>
                  {v.name} version {v.version}
                </ListItem>
              ))}
            </UnorderedList>
          </AlertDescription>
        ) : null}
        {result.blocked.length > 0 ? (
          <AlertDescription fontSize="sm" display="block" mt={1}>
            Blocked until a new version is published and agents bind it:
            <UnorderedList>
              {result.blocked.map((b) => (
                <ListItem key={b.tool_id}>
                  {b.name} ({BLOCK_REASON[b.reason] ?? b.reason})
                </ListItem>
              ))}
            </UnorderedList>
          </AlertDescription>
        ) : null}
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

const CREDENTIAL_BLOCKS_SHARING =
  "Can't be shared: these tools sign in with your institution's credential, which other institutions must never use.";

/** Built outside the component so the cell renderers are not recreated as nested components. */
function buildToolColumns(
  server: ToolServerDetailData,
  canShare: boolean,
  onVisibilityChanged: () => Promise<void>,
): DataTableColumn<ToolItem>[] {
  return [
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
      grow: 2,
      truncate: false,
      cell: (t) => <ToolStatusBadge status={t.status} />,
    },
    {
      id: "visibility",
      header: "Visibility",
      grow: 1,
      truncate: false,
      cell: (t) =>
        t.tenant_id === null ? (
          <OwnerBadge owned={false} global />
        ) : (
          <VisibilityControl
            target="tool"
            id={t.id}
            name={t.name}
            visibility={t.visibility}
            canChange={canShare}
            blockedReason={
              server.credential_id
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

type ToolServerDetailProps = { serverId: string; canManage: boolean; isPlatformAdmin: boolean };

export default function ToolServerDetail({ serverId, canManage, isPlatformAdmin }: Readonly<ToolServerDetailProps>) {
  const queryClient = useQueryClient();
  const [selectedTool, setSelectedTool] = useState<ToolItem | null>(null);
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
        queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolCatalog }),
        queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolLists }),
        queryClient.invalidateQueries({ queryKey: ["tool-versions"] }),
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
      const updated = await updateToolServerStatus(serverId, statusChange.status);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolServer(serverId) }),
        queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolServers }),
        queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolCatalog }),
        queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolLists }),
      ]);
      showToast({ type: "success", message: `Tool server '${updated.name}' is ${updated.status}.` });
      setStatusChange(null);
    } catch (error) {
      showError(error);
    } finally {
      setUpdatingStatus(false);
    }
  };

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
  const canEdit = canManage && !isRetired && (server.owned || (server.tenant_id === null && isPlatformAdmin));
  const toolColumns = buildToolColumns(server, canEdit, async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolServer(serverId) }),
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolLists }),
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolCatalog }),
    ]);
  });

  return (
    <Box>
      <ManagementPageHeader
        title={server.name}
        description={server.endpoint_url}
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
        <SimpleGrid columns={{ base: 1, sm: 2, lg: 5 }} spacing={4}>
          <ReadOnlyField label="Status">
            <StatusBadge status={server.status} />
          </ReadOnlyField>
          <ReadOnlyField label="Type">{SOURCE_TYPE_LABELS[server.source_type] ?? server.source_type}</ReadOnlyField>
          <ReadOnlyField label="Protocol">{server.protocol_version ?? EMPTY_VALUE}</ReadOnlyField>
          <ReadOnlyField label="Credential">{server.credential_id ? "Set" : "None"}</ReadOnlyField>
          <ReadOnlyField label="Registered">{fmtDate(server.created_at)}</ReadOnlyField>
        </SimpleGrid>
        {server.tenant_id === null ? (
          <Text fontSize="sm" color="ink.500">
            {`Platform-global server, available to every ${INSTITUTION.toLowerCase()}.`}
          </Text>
        ) : null}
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
            columns={toolColumns}
            getRowKey={(t) => t.id}
            onRowClick={setSelectedTool}
            rowAriaLabel={(t) => `Open versions of ${t.name}`}
            showRowChevron
            emptyMessage="This server exposes no tools."
            paginate={false}
            autoColumnSort
          />
        </Box>
      </VStack>
      <ToolVersionsDrawer
        tool={selectedTool ? server.tools.find((t) => t.id === selectedTool.id) ?? selectedTool : null}
        serverId={serverId}
        canPublish={canEdit}
        onClose={() => setSelectedTool(null)}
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
