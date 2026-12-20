import {
  Accordion,
  AccordionButton,
  AccordionIcon,
  AccordionItem,
  AccordionPanel,
  Alert,
  AlertDescription,
  AlertIcon,
  Box,
  Button,
  Center,
  HStack,
  SimpleGrid,
  Text,
  VStack,
} from "@chakra-ui/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import React, { useState } from "react";
import ConfirmDialog from "../common/ConfirmDialog";
import FormActions from "../common/FormActions";
import FormDrawer from "../common/FormDrawer";
import LoadingSpinner from "../common/LoadingSpinner";
import ReadOnlyField from "../common/ReadOnlyField";
import StandardModal from "../common/StandardModal";
import ApiErrorAlert from "../agentic/ApiErrorAlert";
import {
  JsonBlock,
  ShortHash,
  SideEffectBadge,
  StatusBadge,
  ToolStatusBadge,
} from "../agentic/agenticDisplay";
import {
  agentRegistryKeys,
  listToolVersions,
  publishToolVersion,
  stepToolVersion,
  type ToolItem,
  type ToolVersionItem,
  type VersionStep,
} from "../../services/agentRegistryService";
import { parseAgenticError, type AgenticApiError } from "../../utils/agenticErrors";
import { showError } from "../../utils/errorHandler";
import { showToast } from "../../utils/toast";
import { fmtDate } from "../../utils/valueFormatters";

function VersionDefinition({ version }: Readonly<{ version: ToolVersionItem }>) {
  return (
    <VStack align="stretch" spacing={4}>
      <Box>
        <Text fontSize="sm" color="ink.500" mb={1}>
          Description
        </Text>
        <Text fontSize="sm" whiteSpace="pre-wrap" wordBreak="break-word">
          {version.description || "No description."}
        </Text>
      </Box>
      <Box>
        <Text fontSize="sm" color="ink.500" mb={1}>
          Input schema
        </Text>
        <JsonBlock value={version.input_schema} label={`Input schema of version ${version.version}`} />
      </Box>
      {version.output_schema ? (
        <Box>
          <Text fontSize="sm" color="ink.500" mb={1}>
            Output schema
          </Text>
          <JsonBlock value={version.output_schema} label={`Output schema of version ${version.version}`} />
        </Box>
      ) : null}
    </VStack>
  );
}

type VersionStepDef = { step: VersionStep; label: string; body: string; colorScheme: string; done: string };

const VERSION_STEPS: Record<VersionStep, VersionStepDef> = {
  deprecate: {
    step: "deprecate",
    label: "Deprecate",
    body: "Agent versions bound to it keep calling it. Deprecate before retiring it.",
    colorScheme: "orange",
    done: "deprecated",
  },
  retire: {
    step: "retire",
    label: "Retire",
    body: "Calls to this version fail, including from published agent versions bound to it. This can't be undone.",
    colorScheme: "red",
    done: "retired",
  },
};

/** The one step a version can take next, by its status. */
const NEXT_STEP: Record<string, VersionStepDef | undefined> = {
  published: VERSION_STEPS.deprecate,
  deprecated: VERSION_STEPS.retire,
};

function NextStepButton({
  version,
  onStep,
}: Readonly<{ version: ToolVersionItem; onStep: (def: VersionStepDef) => void }>) {
  const def = NEXT_STEP[version.status];
  if (!def) return null;
  return (
    <HStack justify="flex-end">
      <Button size="sm" variant="outline" colorScheme={def.colorScheme} onClick={() => onStep(def)}>
        {`${def.label} version ${version.version}`}
      </Button>
    </HStack>
  );
}

type PublishDialogProps = {
  version: ToolVersionItem | null;
  toolName: string;
  isPublishing: boolean;
  error: AgenticApiError | null;
  onClose: () => void;
  onConfirm: () => void;
};

/** Shows exactly what will be frozen: the model sees this description and schema. */
function PublishVersionDialog({
  version,
  toolName,
  isPublishing,
  error,
  onClose,
  onConfirm,
}: Readonly<PublishDialogProps>) {
  return (
    <StandardModal
      isOpen={version !== null}
      onClose={onClose}
      size="3xl"
      scrollBehavior="inside"
      lockDismiss={isPublishing}
      title={`Publish ${toolName} version ${version?.version ?? ""}`}
      description="Review exactly what the model will see. A published version can't be changed."
      footer={
        <FormActions
          submitLabel="Publish"
          onCancel={onClose}
          onSubmit={onConfirm}
          isLoading={isPublishing}
          loadingText="Publishing..."
          pt={0}
        />
      }
    >
      {version ? (
        <VStack align="stretch" spacing={4}>
          {error ? <ApiErrorAlert error={error} title="Could not publish" /> : null}
          <SimpleGrid columns={{ base: 1, md: 3 }} spacing={4}>
            <ReadOnlyField label="Upstream name">{version.upstream_name}</ReadOnlyField>
            <ReadOnlyField label="Side effect">
              <SideEffectBadge sideEffect={version.side_effect} />
            </ReadOnlyField>
            <ReadOnlyField label="Definition hash">
              <ShortHash value={version.definition_hash} />
            </ReadOnlyField>
          </SimpleGrid>
          {version.side_effect === "write" ? (
            <Alert status="warning" borderRadius="md">
              <AlertIcon />
              <AlertDescription fontSize="sm">
                This tool can change data. Agents can call it only when their binding explicitly
                allows it without human approval.
              </AlertDescription>
            </Alert>
          ) : null}
          <VersionDefinition version={version} />
        </VStack>
      ) : null}
    </StandardModal>
  );
}

type ToolVersionsDrawerProps = {
  tool: ToolItem | null;
  serverId: string;
  canPublish: boolean;
  onClose: () => void;
};

export default function ToolVersionsDrawer({
  tool,
  serverId,
  canPublish,
  onClose,
}: Readonly<ToolVersionsDrawerProps>) {
  const queryClient = useQueryClient();
  const [publishTarget, setPublishTarget] = useState<ToolVersionItem | null>(null);
  const [isPublishing, setPublishing] = useState(false);
  const [publishError, setPublishError] = useState<AgenticApiError | null>(null);
  const [stepTarget, setStepTarget] = useState<{ version: ToolVersionItem; def: VersionStepDef } | null>(null);
  const [isStepping, setStepping] = useState(false);

  const versionsQuery = useQuery({
    queryKey: agentRegistryKeys.toolVersions(tool?.id ?? ""),
    queryFn: () => listToolVersions(tool!.id),
    enabled: tool !== null,
  });
  const versions = [...(versionsQuery.data ?? [])].sort((a, b) => b.version - a.version);

  const closePublish = () => {
    if (isPublishing) return;
    setPublishTarget(null);
    setPublishError(null);
  };

  const invalidateVersions = async (toolId: string) => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolVersions(toolId) }),
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolServer(serverId) }),
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolServers }),
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolCatalog }),
      queryClient.invalidateQueries({ queryKey: agentRegistryKeys.toolLists }),
    ]);
  };

  const confirmStep = async () => {
    if (!tool || !stepTarget) return;
    setStepping(true);
    try {
      const updated = await stepToolVersion(tool.id, stepTarget.version.version, stepTarget.def.step);
      await invalidateVersions(tool.id);
      showToast({ type: "success", message: `${tool.name} version ${updated.version} ${stepTarget.def.done}.` });
      setStepTarget(null);
    } catch (error) {
      showError(error);
    } finally {
      setStepping(false);
    }
  };

  const confirmPublish = async () => {
    if (!tool || !publishTarget) return;
    setPublishing(true);
    setPublishError(null);
    try {
      const published = await publishToolVersion(tool.id, publishTarget.version);
      await invalidateVersions(tool.id);
      showToast({ type: "success", message: `${tool.name} version ${published.version} published.` });
      setPublishTarget(null);
    } catch (error) {
      setPublishError(parseAgenticError(error, "Could not publish this version."));
    } finally {
      setPublishing(false);
    }
  };

  const loadError = versionsQuery.isError
    ? parseAgenticError(versionsQuery.error, "Could not load versions.")
    : null;

  return (
    <>
      <FormDrawer
        isOpen={tool !== null}
        onClose={onClose}
        size="wide"
        title={tool?.name ?? "Tool"}
        description="Each version freezes the definition the model sees. Agents bind a specific published version."
        actions={tool ? <ToolStatusBadge status={tool.status} /> : undefined}
        footer={<FormActions hideSubmit cancelLabel="Close" onCancel={onClose} pt={0} />}
      >
        {versionsQuery.isLoading ? (
          <Center py={10}>
            <LoadingSpinner label="Loading versions..." />
          </Center>
        ) : null}
        {loadError ? <ApiErrorAlert error={loadError} title="Could not load versions" /> : null}
        {versionsQuery.isSuccess && versions.length === 0 ? (
          <Text fontSize="sm" color="ink.500">
            No versions.
          </Text>
        ) : null}
        {versions.length > 0 ? (
          <Accordion allowMultiple defaultIndex={[0]}>
            {versions.map((version) => (
              <AccordionItem key={version.id} borderColor="ink.200">
                <h3>
                  <AccordionButton px={2} py={3}>
                    <HStack flex="1" spacing={3} minW={0} textAlign="left" flexWrap="wrap">
                      <Text fontWeight="600" fontSize="sm">
                        Version {version.version}
                      </Text>
                      <StatusBadge status={version.status} />
                      <SideEffectBadge sideEffect={version.side_effect} />
                      <Text fontSize="sm" color="ink.500" isTruncated>
                        {version.upstream_name}
                      </Text>
                    </HStack>
                    <AccordionIcon />
                  </AccordionButton>
                </h3>
                <AccordionPanel px={2} pb={4}>
                  <VStack align="stretch" spacing={4}>
                    <SimpleGrid columns={{ base: 1, md: 3 }} spacing={4}>
                      <ReadOnlyField label="Upstream name">{version.upstream_name}</ReadOnlyField>
                      <ReadOnlyField label="Definition hash">
                        <ShortHash value={version.definition_hash} />
                      </ReadOnlyField>
                      <ReadOnlyField label="Published">
                        {version.published_at ? fmtDate(version.published_at) : "Not published"}
                      </ReadOnlyField>
                      <ReadOnlyField label="Timeout">{`${version.timeout_ms.toLocaleString("en-US")} ms`}</ReadOnlyField>
                      <ReadOnlyField label="Max output">
                        {`${version.max_output_bytes.toLocaleString("en-US")} bytes`}
                      </ReadOnlyField>
                      <ReadOnlyField label="Created">{fmtDate(version.created_at)}</ReadOnlyField>
                    </SimpleGrid>
                    <VersionDefinition version={version} />
                    {canPublish && version.status === "draft" ? (
                      <HStack justify="flex-end">
                        <Button size="sm" onClick={() => setPublishTarget(version)}>
                          Publish version {version.version}
                        </Button>
                      </HStack>
                    ) : null}
                    {canPublish ? (
                      <NextStepButton version={version} onStep={(def) => setStepTarget({ version, def })} />
                    ) : null}
                  </VStack>
                </AccordionPanel>
              </AccordionItem>
            ))}
          </Accordion>
        ) : null}
      </FormDrawer>
      <ConfirmDialog
        isOpen={stepTarget !== null}
        onClose={() => {
          if (!isStepping) setStepTarget(null);
        }}
        onConfirm={() => void confirmStep()}
        title={`${stepTarget?.def.label ?? ""} ${tool?.name ?? "tool"} version ${stepTarget?.version.version ?? ""}?`}
        body={stepTarget?.def.body ?? ""}
        confirmLabel={stepTarget?.def.label}
        confirmColorScheme={stepTarget?.def.colorScheme}
        isConfirmLoading={isStepping}
        isCentered
      />
      <PublishVersionDialog
        version={publishTarget}
        toolName={tool?.name ?? "tool"}
        isPublishing={isPublishing}
        error={publishError}
        onClose={closePublish}
        onConfirm={() => void confirmPublish()}
      />
    </>
  );
}
