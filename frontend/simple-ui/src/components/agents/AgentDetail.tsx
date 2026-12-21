import {
  Box,
  Button,
  Center,
  HStack,
  SimpleGrid,
  Tab,
  TabList,
  TabPanel,
  TabPanels,
  Tabs,
  Text,
  VStack,
} from "@chakra-ui/react";
import { CopyIcon, EditIcon, ViewIcon } from "@chakra-ui/icons";
import { FiArchive, FiSlash, FiUploadCloud } from "react-icons/fi";
import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/router";
import React, { useMemo, useState } from "react";
import ConfirmDialog from "../common/ConfirmDialog";
import LoadingSpinner from "../common/LoadingSpinner";
import ManagementPageHeader from "../common/ManagementPageHeader";
import ReadOnlyField from "../common/ReadOnlyField";
import DataTable, { createActionsColumn, type DataTableColumn } from "../common/table";
import { buildManageCrumbs } from "../common/PageBreadcrumb";
import ApiErrorAlert, { NotFoundAlert } from "../agentic/ApiErrorAlert";
import { ShortHash, StatusBadge } from "../agentic/agenticDisplay";
import VisibilityControl, { NOT_PUBLISHED_BLOCKS_SHARING, VisibilityBadge } from "../agentic/VisibilityControl";
import AgentPlayground from "./AgentPlayground";
import AgentRunHistory from "./AgentRunHistory";
import AgentVersionDrawer, { type AgentVersionDrawerTarget } from "./AgentVersionDrawer";
import {
  agentRegistryKeys,
  createAgentVersion,
  getAgentVersion,
  publishAgentVersion,
  stepAgentVersion,
  updateAgentStatus,
  type AgentStatus,
  type AgentVersionSummary,
  type VersionStep,
} from "../../services/agentRegistryService";
import { latestPublishedVersion, useAgentDetail } from "../../hooks/useAgentRegistry";
import { parseAgenticError, type AgenticApiError } from "../../utils/agenticErrors";
import { showError } from "../../utils/errorHandler";
import { showToast } from "../../utils/toast";
import { fmtDate } from "../../utils/valueFormatters";

type StatusChange = { status: AgentStatus; label: string; body: string; colorScheme: string };

const STATUS_CHANGES: Record<string, StatusChange> = {
  suspend: {
    status: "suspended",
    label: "Suspend",
    body: "New runs are rejected and runs in progress fail at their next step. You can activate the agent again.",
    colorScheme: "orange",
  },
  activate: {
    status: "active",
    label: "Activate",
    body: "The agent accepts new runs again.",
    colorScheme: "green",
  },
  retire: {
    status: "retired",
    label: "Retire",
    body: "The agent stops accepting runs and can't be edited or activated again. This can't be undone.",
    colorScheme: "red",
  },
};

type VersionStepDef = { step: VersionStep; label: string; body: string; colorScheme: string; done: string };

const VERSION_STEPS: Record<VersionStep, VersionStepDef> = {
  deprecate: {
    step: "deprecate",
    label: "Deprecate",
    body: "Runs that name this version still start; runs without a version use the highest published one. A deprecated version can only be retired next.",
    colorScheme: "orange",
    done: "deprecated",
  },
  retire: {
    step: "retire",
    label: "Retire",
    body: "This version can no longer be run. This can't be undone.",
    colorScheme: "red",
    done: "retired",
  },
};

const TABS = ["versions", "runs", "playground"] as const;

/** The status changes a manager can make from each agent status; a retired agent allows none. */
function statusActionsFor(status: AgentStatus): StatusChange[] {
  if (status === "retired") return [];
  return status === "active"
    ? [STATUS_CHANGES.suspend, STATUS_CHANGES.retire]
    : [STATUS_CHANGES.activate, STATUS_CHANGES.retire];
}

/** The version table's data columns; the actions column depends on component state. */
const VERSION_INFO_COLUMNS: DataTableColumn<AgentVersionSummary>[] = [
  {
    id: "version",
    header: "Version",
    grow: 1,
    cell: (v) => (
      <Text fontSize="sm" fontWeight="medium">
        v{v.version}
      </Text>
    ),
  },
  { id: "status", header: "Status", grow: 1, cell: (v) => <StatusBadge status={v.status} /> },
  {
    id: "published",
    header: "Published",
    grow: 2,
    cell: (v) => <Text fontSize="sm">{v.published_at ? fmtDate(v.published_at) : "—"}</Text>,
  },
  { id: "hash", header: "Spec hash", grow: 1, cell: (v) => <ShortHash value={v.spec_hash} /> },
];

type AgentDetailProps = {
  agentId: string;
  canManage: boolean;
  canRun: boolean;
};

export default function AgentDetail({
  agentId,
  canManage: canManageRegistry,
  canRun: canRunAgents,
}: Readonly<AgentDetailProps>) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const detailQuery = useAgentDetail(agentId);
  const agent = detailQuery.data;
  // Another institution's agent is read-only here. A shared one can still be
  // run; a private one (the adopter admin's view) can't.
  const canManage = canManageRegistry && (agent?.owned ?? false);
  const canRun = canRunAgents && (agent === undefined || agent.owned || agent.visibility === "public");

  const [drawer, setDrawer] = useState<AgentVersionDrawerTarget | null>(null);
  const [loadingVersion, setLoadingVersion] = useState<number | null>(null);
  const [copyingFrom, setCopyingFrom] = useState<number | null>(null);
  const [publishTarget, setPublishTarget] = useState<AgentVersionSummary | null>(null);
  const [isPublishing, setPublishing] = useState(false);
  const [publishError, setPublishError] = useState<AgenticApiError | null>(null);
  const [statusChange, setStatusChange] = useState<StatusChange | null>(null);
  const [isUpdatingStatus, setUpdatingStatus] = useState(false);
  const [versionStep, setVersionStep] = useState<{ version: AgentVersionSummary; def: VersionStepDef } | null>(null);
  const [isStepping, setStepping] = useState(false);

  const availableTabs = canRun ? TABS : (["versions"] as const);
  const tabParam = typeof router.query.tab === "string" ? router.query.tab : "";
  const tabIndex = Math.max(0, (availableTabs as readonly string[]).indexOf(tabParam));
  const setTab = (index: number) => {
    const tab = availableTabs[index];
    void router.replace(
      { pathname: router.pathname, query: { ...router.query, tab } },
      undefined,
      { shallow: true },
    );
  };

  const invalidateAgent = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.agent(agentId) }),
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.agents }),
    ]);
  };

  const openVersion = async (summary: AgentVersionSummary) => {
    setLoadingVersion(summary.version);
    try {
      const version = await queryClient.fetchQuery({
        queryKey: agentRegistryKeys.agentVersion(agentId, summary.version),
        queryFn: () => getAgentVersion(agentId, summary.version),
        staleTime: 0,
      });
      const editable = canManage && version.status === "draft" && agent?.status !== "retired";
      setDrawer({ mode: editable ? "edit" : "view", agentId, version });
    } catch (error) {
      showError(error);
    } finally {
      setLoadingVersion(null);
    }
  };

  const copyVersion = async (summary: AgentVersionSummary) => {
    setCopyingFrom(summary.version);
    try {
      const created = await createAgentVersion(agentId, summary.version);
      queryClient.setQueryData(agentRegistryKeys.agentVersion(agentId, created.version), created);
      await invalidateAgent();
      showToast({ type: "success", message: `Version ${created.version} created from version ${summary.version}.` });
      setDrawer({ mode: "edit", agentId, version: created });
    } catch (error) {
      showError(error);
    } finally {
      setCopyingFrom(null);
    }
  };

  const confirmPublish = async () => {
    if (!publishTarget) return;
    setPublishing(true);
    setPublishError(null);
    try {
      const published = await publishAgentVersion(agentId, publishTarget.version);
      queryClient.setQueryData(agentRegistryKeys.agentVersion(agentId, published.version), published);
      await invalidateAgent();
      showToast({ type: "success", message: `Version ${published.version} published.` });
      setPublishTarget(null);
    } catch (error) {
      setPublishError(parseAgenticError(error, "Could not publish this version."));
    } finally {
      setPublishing(false);
    }
  };

  const confirmVersionStep = async () => {
    if (!versionStep) return;
    setStepping(true);
    try {
      const updated = await stepAgentVersion(agentId, versionStep.version.version, versionStep.def.step);
      queryClient.setQueryData(agentRegistryKeys.agentVersion(agentId, updated.version), updated);
      await invalidateAgent();
      showToast({ type: "success", message: `Version ${updated.version} ${versionStep.def.done}.` });
      setVersionStep(null);
    } catch (error) {
      showError(error);
    } finally {
      setStepping(false);
    }
  };

  const confirmStatusChange = async () => {
    if (!statusChange) return;
    setUpdatingStatus(true);
    try {
      const updated = await updateAgentStatus(agentId, statusChange.status);
      await invalidateAgent();
      showToast({ type: "success", message: `Agent '${updated.name}' is ${updated.status}.` });
      setStatusChange(null);
    } catch (error) {
      showError(error);
    } finally {
      setUpdatingStatus(false);
    }
  };

  const isRetired = agent?.status === "retired";
  const versions = useMemo(
    () => [...(agent?.versions ?? [])].sort((a, b) => b.version - a.version),
    [agent?.versions],
  );

  const columns: DataTableColumn<AgentVersionSummary>[] = [
      ...VERSION_INFO_COLUMNS,
      createActionsColumn<AgentVersionSummary>({
        actionCount: 3,
        getActions: (v) => {
          const editable = canManage && v.status === "draft" && !isRetired;
          return [
            {
              id: editable ? "edit" : "view",
              label: editable ? `Edit version ${v.version}` : `View version ${v.version}`,
              icon: editable ? <EditIcon /> : <ViewIcon />,
              onClick: () => void openVersion(v),
              isLoading: loadingVersion === v.version,
            },
            {
              id: "copy",
              label: `New version from version ${v.version}`,
              icon: <CopyIcon />,
              onClick: () => void copyVersion(v),
              visible: canManage && !isRetired,
              isLoading: copyingFrom === v.version,
              disabled: copyingFrom !== null,
            },
            {
              id: "publish",
              label: `Publish version ${v.version}`,
              icon: <FiUploadCloud />,
              onClick: () => {
                setPublishError(null);
                setPublishTarget(v);
              },
              visible: canManage && !isRetired && v.status === "draft",
            },
            {
              id: "deprecate",
              label: `Deprecate version ${v.version}`,
              icon: <FiArchive />,
              onClick: () => setVersionStep({ version: v, def: VERSION_STEPS.deprecate }),
              visible: canManage && v.status === "published",
            },
            {
              id: "retire",
              label: `Retire version ${v.version}`,
              icon: <FiSlash />,
              onClick: () => setVersionStep({ version: v, def: VERSION_STEPS.retire }),
              visible: canManage && v.status === "deprecated",
            },
          ];
        },
      }),
  ];

  const crumbs = buildManageCrumbs({ label: "Agents", href: "/agents" }, agent?.name ?? "Agent");

  if (detailQuery.isLoading) {
    return (
      <Center h="300px">
        <LoadingSpinner size="lg" label="Loading agent..." />
      </Center>
    );
  }
  if (detailQuery.isError || !agent) {
    const error = parseAgenticError(detailQuery.error, "Could not load this agent.");
    return (
      <Box>
        <ManagementPageHeader title="Agent" crumbs={crumbs} />
        {error.status === 404 ? (
          <NotFoundAlert message="This agent doesn't exist, or its institution doesn't share it with yours." />
        ) : (
          <ApiErrorAlert error={error} title="Could not load the agent" />
        )}
      </Box>
    );
  }

  const latest = latestPublishedVersion(agent.versions);
  const statusActions = canManage ? statusActionsFor(agent.status) : [];

  return (
    <Box>
      <ManagementPageHeader
        title={agent.name}
        crumbs={crumbs}
        actions={
          statusActions.length ? (
            <HStack spacing={2}>
              {statusActions.map((action) => (
                <Button
                  key={action.status}
                  size="sm"
                  variant="outline"
                  colorScheme={action.colorScheme}
                  onClick={() => setStatusChange(action)}
                >
                  {action.label}
                </Button>
              ))}
            </HStack>
          ) : undefined
        }
      />
      <VStack align="stretch" spacing={5}>
        <SimpleGrid columns={{ base: 1, sm: 2, lg: 5 }} spacing={4}>
          <ReadOnlyField label="Status">
            <StatusBadge status={agent.status} />
          </ReadOnlyField>
          <ReadOnlyField label="Latest published">{latest === null ? "None" : `v${latest}`}</ReadOnlyField>
          <ReadOnlyField label="Visibility">
            {agent.owned ? (
              <VisibilityControl
                target="agent"
                id={agent.id}
                name={agent.name}
                visibility={agent.visibility}
                canChange={canManage && agent.status !== "retired"}
                blockedReason={latest === null ? NOT_PUBLISHED_BLOCKS_SHARING : undefined}
                onChanged={invalidateAgent}
              />
            ) : (
              <HStack spacing={2}>
                <VisibilityBadge visibility={agent.visibility} />
                <Text fontSize="sm" color="ink.500">
                  Owned by another institution
                </Text>
              </HStack>
            )}
          </ReadOnlyField>
          <ReadOnlyField label="Created">{fmtDate(agent.created_at)}</ReadOnlyField>
          <ReadOnlyField label="Updated">{fmtDate(agent.updated_at)}</ReadOnlyField>
        </SimpleGrid>
        <Tabs colorScheme="blue" isLazy index={tabIndex} onChange={setTab}>
          <TabList>
            <Tab fontWeight="semibold">Versions</Tab>
            {canRun ? <Tab fontWeight="semibold">Runs</Tab> : null}
            {canRun ? <Tab fontWeight="semibold">Playground</Tab> : null}
          </TabList>
          <TabPanels>
            <TabPanel px={0} pt={5}>
              <DataTable
                layout="admin"
                items={versions}
                columns={columns}
                getRowKey={(v) => v.id}
                onRowClick={(v) => void openVersion(v)}
                rowAriaLabel={(v) => `Open version ${v.version}`}
                emptyMessage="No versions."
                paginate={false}
              />
            </TabPanel>
            {canRun ? (
              <TabPanel px={0} pt={5}>
                <AgentRunHistory agentId={agentId} />
              </TabPanel>
            ) : null}
            {canRun ? (
              <TabPanel px={0} pt={5}>
                <AgentPlayground key={`${agent.status}-${latest ?? 0}`} agent={agent} />
              </TabPanel>
            ) : null}
          </TabPanels>
        </Tabs>
      </VStack>

      <AgentVersionDrawer target={drawer} onClose={() => setDrawer(null)} />

      <ConfirmDialog
        isOpen={publishTarget !== null}
        onClose={() => {
          if (!isPublishing) setPublishTarget(null);
        }}
        onConfirm={() => void confirmPublish()}
        title={`Publish version ${publishTarget?.version ?? ""}?`}
        body={
          <VStack align="stretch" spacing={3}>
            <Text fontSize="sm">
              The platform checks the model, the bound tools and the limits, then freezes this version. Published
              versions can&apos;t be edited.
            </Text>
            {publishError ? <ApiErrorAlert error={publishError} title="Publish failed" /> : null}
          </VStack>
        }
        confirmLabel="Publish"
        confirmColorScheme="blue"
        isConfirmLoading={isPublishing}
        confirmLoadingText="Publishing..."
        isCentered
      />

      <ConfirmDialog
        isOpen={versionStep !== null}
        onClose={() => {
          if (!isStepping) setVersionStep(null);
        }}
        onConfirm={() => void confirmVersionStep()}
        title={`${versionStep?.def.label ?? ""} version ${versionStep?.version.version ?? ""}?`}
        body={versionStep?.def.body ?? ""}
        confirmLabel={versionStep?.def.label}
        confirmColorScheme={versionStep?.def.colorScheme}
        isConfirmLoading={isStepping}
        isCentered
      />

      <ConfirmDialog
        isOpen={statusChange !== null}
        onClose={() => setStatusChange(null)}
        onConfirm={() => void confirmStatusChange()}
        title={`${statusChange?.label ?? ""} ${agent.name}?`}
        body={statusChange?.body ?? ""}
        confirmLabel={statusChange?.label}
        confirmColorScheme={statusChange?.colorScheme}
        isConfirmLoading={isUpdatingStatus}
        isCentered
      />
    </Box>
  );
}
