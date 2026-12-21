import { Alert, AlertDescription, AlertIcon, VStack } from "@chakra-ui/react";
import { useQueryClient } from "@tanstack/react-query";
import React, { useState } from "react";
import FormActions from "../common/FormActions";
import FormDrawer from "../common/FormDrawer";
import ApiErrorAlert from "../agentic/ApiErrorAlert";
import AgentVersionFields from "./AgentVersionFields";
import AgentVersionView from "./AgentVersionView";
import {
  agentRegistryKeys,
  createAgent,
  updateAgentVersion,
  type AgentItem,
  type AgentVersionItem,
} from "../../services/agentRegistryService";
import { useLlmServices, useToolCatalog } from "../../hooks/useAgentRegistry";
import { parseAgenticError, type AgenticApiError } from "../../utils/agenticErrors";
import { showToast } from "../../utils/toast";
import {
  bodyFromForm,
  emptyAgentForm,
  formFromVersion,
  unapprovedWriteBindings,
  validateAgentForm,
  type AgentFormErrors,
  type AgentFormState,
  type BindingDraft,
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

function initialForm(target: AgentVersionDrawerTarget | null): AgentFormState {
  if (!target || target.mode === "create") return emptyAgentForm();
  return formFromVersion(target.version);
}

type EditableTarget = Exclude<AgentVersionDrawerTarget, { mode: "view" }>;
type QueryClient = ReturnType<typeof useQueryClient>;
type LlmServices = ReturnType<typeof useLlmServices>;
type ToolCatalog = ReturnType<typeof useToolCatalog>;

const DESCRIPTIONS: Record<AgentVersionDrawerTarget["mode"], string> = {
  create: "The agent starts with a draft version 1. Publish it to run it.",
  edit: "Drafts can be edited until they are published.",
  view: "Published versions are read-only. Create a new version to change them.",
};

function drawerTitle(target: AgentVersionDrawerTarget | null): string {
  if (!target) return "";
  if (target.mode === "create") return "Create agent";
  return `Version ${target.version.version}`;
}

function unapprovedMessage(unapproved: BindingDraft[]): string {
  const plural = unapproved.length > 1;
  const names = unapproved.map((b) => b.exposedName || "(unnamed)").join(", ");
  return `Write tool${plural ? "s" : ""} ${names} need${plural ? "" : "s"} your approval below before this version can be published.`;
}

/** Persist the form; resolves to the new agent when one was created, otherwise null. */
async function saveTarget(target: EditableTarget, form: AgentFormState, queryClient: QueryClient): Promise<AgentItem | null> {
  const body = bodyFromForm(form);
  if (target.mode === "create") {
    const created = await createAgent({ ...body, name: form.name });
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
  onChange: (form: AgentFormState) => void;
  errors: AgentFormErrors;
  isCreate: boolean;
  apiError: AgenticApiError | null;
  llm: LlmServices;
  catalog: ToolCatalog;
};

function AgentVersionEditor({ form, onChange, errors, isCreate, apiError, llm, catalog }: Readonly<AgentVersionEditorProps>) {
  const unapproved = unapprovedWriteBindings(form, catalog.byVersionId);
  const errorTitle = isCreate ? "Could not create the agent" : "Could not save";
  const servicesError = llm.query.isError ? "Could not load LLM services." : null;
  const catalogError = catalog.query.isError
    ? parseAgenticError(catalog.query.error, "Could not load tools.").message
    : null;

  return (
    <VStack align="stretch" spacing={4}>
      {apiError ? <ApiErrorAlert error={apiError} title={errorTitle} /> : null}
      {unapproved.length > 0 ? (
        <Alert status="warning" borderRadius="md">
          <AlertIcon />
          <AlertDescription fontSize="sm">{unapprovedMessage(unapproved)}</AlertDescription>
        </Alert>
      ) : null}
      <AgentVersionFields
        form={form}
        onChange={onChange}
        errors={errors}
        showName={isCreate}
        services={llm.services}
        isServicesLoading={llm.query.isLoading}
        servicesError={servicesError}
        catalog={catalog.entries}
        byVersionId={catalog.byVersionId}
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
  const [form, setForm] = useState<AgentFormState>(() => initialForm(target));
  const [formFor, setFormFor] = useState<AgentVersionDrawerTarget | null>(target);
  const [submitted, setSubmitted] = useState(false);
  const [isSaving, setSaving] = useState(false);
  const [apiError, setApiError] = useState<AgenticApiError | null>(null);

  // Reset the form when a different target opens (state derived from props).
  if (formFor !== target) {
    setFormFor(target);
    setForm(initialForm(target));
    setSubmitted(false);
    setApiError(null);
  }

  const llm = useLlmServices();
  const catalog = useToolCatalog(target !== null);

  const isCreate = target?.mode === "create";
  const isView = target?.mode === "view";
  const errors = submitted ? validateAgentForm(form, { requireName: isCreate }) : {};

  const handleSave = async () => {
    if (!target || target.mode === "view") return;
    setSubmitted(true);
    setApiError(null);
    if (Object.keys(validateAgentForm(form, { requireName: isCreate })).length > 0) return;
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
          byVersionId={catalog.byVersionId}
        />
      ) : null}
      {target && target.mode !== "view" ? (
        <AgentVersionEditor
          form={form}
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
