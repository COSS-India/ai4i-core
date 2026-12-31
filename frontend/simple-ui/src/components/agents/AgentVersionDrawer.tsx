import { Center, VStack } from "@chakra-ui/react";
import { useQueryClient } from "@tanstack/react-query";
import React, { useState } from "react";
import FormActions from "../common/FormActions";
import FormDrawer from "../common/FormDrawer";
import ApiErrorAlert from "../agentic/ApiErrorAlert";
import LoadErrorAlert from "../agentic/LoadErrorAlert";
import LoadingSpinner from "../common/LoadingSpinner";
import AgentVersionFields from "./AgentVersionFields";
import AgentVersionView from "./AgentVersionView";
import {
  agentRegistryKeys,
  createAgent,
  updateAgentVersion,
  type AgentItem,
  type AgentVersionItem,
} from "../../services/agentRegistryService";
import { useLlmServices, useRegistryLimits, useToolCatalog } from "../../hooks/useAgentRegistry";
import { parseAgenticError, type AgenticApiError } from "../../utils/agenticErrors";
import { showToast } from "../../utils/toast";
import {
  bodyFromForm,
  emptyAgentForm,
  formFromVersion,
  validateAgentForm,
  type AgentFormErrors,
  type AgentFormState,
  type AgentRegistryLimits,
} from "./agentForm";

export type AgentVersionDrawerTarget =
  | { mode: "create" }
  | { mode: "edit"; agentId: string; version: AgentVersionItem }
  | { mode: "view"; agentId: string; version: AgentVersionItem };

type AgentVersionDrawerProps = {
  target: AgentVersionDrawerTarget | null;
  onClose: () => void;
  onCreated?: (agent: AgentItem) => void;
};

function initialForm(target: AgentVersionDrawerTarget | null, limits: AgentRegistryLimits | undefined): AgentFormState {
  if (target && target.mode !== "create") return formFromVersion(target.version);
  return emptyAgentForm(limits);
}

type EditableTarget = Exclude<AgentVersionDrawerTarget, { mode: "view" }>;
type QueryClient = ReturnType<typeof useQueryClient>;
type LlmServices = ReturnType<typeof useLlmServices>;
type ToolCatalog = ReturnType<typeof useToolCatalog>;

const DESCRIPTIONS: Record<AgentVersionDrawerTarget["mode"], string> = {
  create: "The agent starts with a draft version 1. Test and approve it to publish it.",
  edit: "Drafts and failed versions can be edited; saving a failed version makes it a draft again.",
  view: "Published versions are read-only. Create a new version to change them.",
};

function drawerTitle(target: AgentVersionDrawerTarget | null): string {
  if (!target) return "";
  if (target.mode === "create") return "Create agent";
  return `Version ${target.version.version}`;
}

/** Persist the form; resolves to the new agent when one was created, otherwise null. */
async function saveTarget(target: EditableTarget, form: AgentFormState, queryClient: QueryClient): Promise<AgentItem | null> {
  const body = bodyFromForm(form);
  if (target.mode === "create") {
    const created = await createAgent({ ...body, name: form.name, visibility: form.visibility });
    await queryClient.invalidateQueries({ queryKey: agentRegistryKeys.agents });
    showToast({ type: "success", message: `Agent '${created.agent.name}' created as a draft.` });
    return created.agent;
  }
  const saved = await updateAgentVersion(target.agentId, target.version.version, body);
  queryClient.setQueryData(agentRegistryKeys.agentVersion(target.agentId, saved.version), saved);
  await queryClient.invalidateQueries({ queryKey: agentRegistryKeys.agent(target.agentId) });
  showToast({ type: "success", message: `Version ${saved.version} saved.` });
  return null;
}

type DrawerFooterProps = {
  isView: boolean;
  isCreate: boolean;
  isSaving: boolean;
  onClose: () => void;
  onSave: () => void;
};

function DrawerFooter({ isView, isCreate, isSaving, onClose, onSave }: Readonly<DrawerFooterProps>) {
  if (isView) return <FormActions hideSubmit cancelLabel="Close" onCancel={onClose} pt={0} />;
  return (
    <FormActions
      submitLabel={isCreate ? "Create agent" : "Save draft"}
      onCancel={onClose}
      onSubmit={onSave}
      isLoading={isSaving}
      loadingText="Saving..."
      justify="space-between"
      pt={0}
    />
  );
}

type AgentVersionEditorProps = {
  form: AgentFormState;
  limits: AgentRegistryLimits;
  onChange: (form: AgentFormState) => void;
  errors: AgentFormErrors;
  isCreate: boolean;
  apiError: AgenticApiError | null;
  llm: LlmServices;
  catalog: ToolCatalog;
};

function AgentVersionEditor({
  form,
  limits,
  onChange,
  errors,
  isCreate,
  apiError,
  llm,
  catalog,
}: Readonly<AgentVersionEditorProps>) {
  const errorTitle = isCreate ? "Could not create the agent" : "Could not save";
  const servicesError = llm.query.isError ? "Could not load LLM services." : null;
  const catalogError = catalog.query.isError
    ? parseAgenticError(catalog.query.error, "Could not load tools.").message
    : null;

  return (
    <VStack align="stretch" spacing={4}>
      {apiError ? <ApiErrorAlert error={apiError} title={errorTitle} /> : null}
      <AgentVersionFields
        form={form}
        limits={limits}
        onChange={onChange}
        errors={errors}
        showName={isCreate}
        services={llm.services}
        isServicesLoading={llm.query.isLoading}
        servicesError={servicesError}
        catalog={catalog.entries}
        byToolId={catalog.byToolId}
        isCatalogLoading={catalog.query.isLoading}
        catalogError={catalogError}
        catalogTruncated={catalog.truncated}
      />
    </VStack>
  );
}

/** Create an agent (version 1 draft), edit a draft version, or view any version. */
export default function AgentVersionDrawer({ target, onClose, onCreated }: Readonly<AgentVersionDrawerProps>) {
  const queryClient = useQueryClient();
  const limitsQuery = useRegistryLimits("agents");
  const limits = limitsQuery.data?.agent;
  // The form is built once the platform's limits are known: a new agent starts at their defaults.
  const formTarget = limits ? target : null;
  const [form, setForm] = useState<AgentFormState>(() => initialForm(formTarget, limits));
  const [formFor, setFormFor] = useState<AgentVersionDrawerTarget | null>(formTarget);
  const [submitted, setSubmitted] = useState(false);
  const [isSaving, setSaving] = useState(false);
  const [apiError, setApiError] = useState<AgenticApiError | null>(null);

  // Reset the form when a different target opens (state derived from props).
  if (formFor !== formTarget) {
    setFormFor(formTarget);
    setForm(initialForm(formTarget, limits));
    setSubmitted(false);
    setApiError(null);
  }

  const llm = useLlmServices();
  const catalog = useToolCatalog(target !== null);

  const isCreate = target?.mode === "create";
  const isView = target?.mode === "view";
  const errors = submitted && limits ? validateAgentForm(form, { requireName: isCreate, limits }) : {};

  const handleSave = async () => {
    if (!target || target.mode === "view" || !limits) return;
    setSubmitted(true);
    setApiError(null);
    if (Object.keys(validateAgentForm(form, { requireName: isCreate, limits })).length > 0) return;
    setSaving(true);
    try {
      const createdAgent = await saveTarget(target, form, queryClient);
      onClose();
      if (createdAgent) onCreated?.(createdAgent);
    } catch (error) {
      setApiError(parseAgenticError(error, isCreate ? "Could not create the agent." : "Could not save this version."));
    } finally {
      setSaving(false);
    }
  };

  return (
    <FormDrawer
      isOpen={target !== null}
      onClose={onClose}
      size="wide"
      lockDismiss={isSaving}
      title={drawerTitle(target)}
      description={target ? DESCRIPTIONS[target.mode] : undefined}
      footer={
        <DrawerFooter
          isView={isView}
          isCreate={isCreate}
          isSaving={isSaving}
          onClose={onClose}
          onSave={() => void handleSave()}
        />
      }
    >
      {target?.mode === "view" ? (
        <AgentVersionView
          version={target.version}
          modelName={llm.nameById.get(target.version.model_service_id)}
          byToolId={catalog.byToolId}
        />
      ) : null}
      {target && target.mode !== "view" && limitsQuery.isError ? (
        <LoadErrorAlert
          error={parseAgenticError(limitsQuery.error, "Could not load the platform limits.")}
          onRetry={() => void limitsQuery.refetch()}
        />
      ) : null}
      {target && target.mode !== "view" && !limits && !limitsQuery.isError ? (
        <Center py={10}>
          <LoadingSpinner size="lg" label="Loading..." />
        </Center>
      ) : null}
      {target && target.mode !== "view" && limits ? (
        <AgentVersionEditor
          form={form}
          limits={limits}
          onChange={setForm}
          errors={errors}
          isCreate={isCreate}
          apiError={apiError}
          llm={llm}
          catalog={catalog}
        />
      ) : null}
    </FormDrawer>
  );
}
