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
  type AgentFormState,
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
  const unapproved = unapprovedWriteBindings(form, catalog.byVersionId);

  const handleSave = async () => {
    if (!target || target.mode === "view") return;
    setSubmitted(true);
    setApiError(null);
    if (Object.keys(validateAgentForm(form, { requireName: isCreate })).length > 0) return;
    setSaving(true);
    try {
      const body = bodyFromForm(form);
      if (target.mode === "create") {
        const created = await createAgent({ ...body, name: form.name });
        await queryClient.invalidateQueries({ queryKey: agentRegistryKeys.agents });
        showToast({ type: "success", message: `Agent '${created.agent.name}' created as a draft.` });
        onClose();
        onCreated?.(created.agent);
      } else {
        const saved = await updateAgentVersion(target.agentId, target.version.version, body);
        queryClient.setQueryData(agentRegistryKeys.agentVersion(target.agentId, saved.version), saved);
        await queryClient.invalidateQueries({ queryKey: agentRegistryKeys.agent(target.agentId) });
        showToast({ type: "success", message: `Version ${saved.version} saved.` });
        onClose();
      }
    } catch (error) {
      setApiError(parseAgenticError(error, isCreate ? "Could not create the agent." : "Could not save this version."));
    } finally {
      setSaving(false);
    }
  };

  const title = !target
    ? ""
    : target.mode === "create"
      ? "Create agent"
      : `Version ${target.version.version}`;
  const description = !target
    ? undefined
    : target.mode === "create"
      ? "The agent starts with a draft version 1. Publish it to run it."
      : target.mode === "edit"
        ? "Drafts can be edited until they are published."
        : "Published versions are read-only. Create a new version to change them.";

  return (
    <FormDrawer
      isOpen={target !== null}
      onClose={onClose}
      size="wide"
      lockDismiss={isSaving}
      title={title}
      description={description}
      footer={
        isView ? (
          <FormActions hideSubmit cancelLabel="Close" onCancel={onClose} pt={0} />
        ) : (
          <FormActions
            submitLabel={isCreate ? "Create agent" : "Save draft"}
            onCancel={onClose}
            onSubmit={() => void handleSave()}
            isLoading={isSaving}
            loadingText="Saving..."
            justify="space-between"
            pt={0}
          />
        )
      }
    >
      {target && target.mode === "view" ? (
        <AgentVersionView
          version={target.version}
          modelName={llm.nameById.get(target.version.model_service_id)}
          byVersionId={catalog.byVersionId}
        />
      ) : null}
      {target && target.mode !== "view" ? (
        <VStack align="stretch" spacing={4}>
          {apiError ? <ApiErrorAlert error={apiError} title={isCreate ? "Could not create the agent" : "Could not save"} /> : null}
          {unapproved.length > 0 ? (
            <Alert status="warning" borderRadius="md">
              <AlertIcon />
              <AlertDescription fontSize="sm">
                {`Write tool${unapproved.length > 1 ? "s" : ""} ${unapproved.map((b) => b.exposedName || "(unnamed)").join(", ")} need${unapproved.length > 1 ? "" : "s"} your approval below before this version can be published.`}
              </AlertDescription>
            </Alert>
          ) : null}
          <AgentVersionFields
            form={form}
            onChange={setForm}
            errors={errors}
            showName={isCreate}
            services={llm.services}
            isServicesLoading={llm.query.isLoading}
            servicesError={llm.query.isError ? "Could not load LLM services." : null}
            catalog={catalog.entries}
            byVersionId={catalog.byVersionId}
            isCatalogLoading={catalog.query.isLoading}
            catalogError={catalog.query.isError ? parseAgenticError(catalog.query.error, "Could not load tools.").message : null}
          />
        </VStack>
      ) : null}
    </FormDrawer>
  );
}
