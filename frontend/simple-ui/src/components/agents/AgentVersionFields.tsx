import {
  Alert,
  AlertDescription,
  AlertIcon,
  Box,
  Button,
  Checkbox,
  FormControl,
  FormErrorMessage,
  HStack,
  IconButton,
  Input,
  NumberInput,
  NumberInputField,
  Select,
  SimpleGrid,
  Switch,
  Text,
  Textarea,
  VStack,
} from "@chakra-ui/react";
import { AddIcon, DeleteIcon } from "@chakra-ui/icons";
import { useQuery } from "@tanstack/react-query";
import React from "react";
import FieldHint from "../common/FieldHint";
import FieldLabel from "../common/FieldLabel";
import FormSection from "../common/FormSection";
import { ListCutNotice, SideEffectBadge, ToolStatusBadge } from "../agentic/agenticDisplay";
import { FIELD_HINTS } from "../../config/fieldHints";
import type { BindableToolVersion } from "../../services/agentRegistryService";
import type { LLMServiceDetailsResponse } from "../../services/llmService";
import { listSkills, skillsKeys } from "../../services/skillsService";
import {
  LIMIT_FIELDS,
  bindableToolVersions,
  PLATFORM_LIMIT_MAXIMA,
  newBindingKey,
  newSkillKey,
  type AgentFormErrors,
  type AgentFormState,
  type BindingDraft,
  type LimitKey,
  type SkillDraft,
} from "./agentForm";

const HINTS = FIELD_HINTS.agent;
const LIMIT_HINTS = HINTS as unknown as Record<string, { tip: string }>;

type BindingsEditorProps = {
  bindings: BindingDraft[];
  onChange: (bindings: BindingDraft[]) => void;
  catalog: BindableToolVersion[];
  byVersionId: ReadonlyMap<string, BindableToolVersion>;
  isCatalogLoading: boolean;
  catalogError: string | null;
  catalogTruncated: boolean;
  errors: AgentFormErrors;
};

function optionLabel(entry: BindableToolVersion): string {
  // Another institution's public tool; a global one has no tenant.
  const shared = !entry.owned && entry.tenant_id !== null ? " · shared" : "";
  return `${entry.tool_name} · v${entry.version} · ${entry.side_effect}${shared}`;
}

function BindingsEditor({
  bindings,
  onChange,
  catalog,
  byVersionId,
  isCatalogLoading,
  catalogError,
  catalogTruncated,
  errors,
}: Readonly<BindingsEditorProps>) {
  // Only published versions can be bound; a version already bound stays listed.
  const bindable = bindableToolVersions(catalog);
  const servers = Array.from(new Map(bindable.map((e) => [e.tool_server_id, e.tool_server_name])).entries());

  const patch = (key: string, change: Partial<BindingDraft>) =>
    onChange(bindings.map((b) => (b.key === key ? { ...b, ...change } : b)));

  const pickVersion = (binding: BindingDraft, versionId: string) => {
    const entry = byVersionId.get(versionId);
    const keepName = binding.exposedName && binding.toolVersionId;
    patch(binding.key, {
      toolVersionId: versionId,
      exposedName: keepName ? binding.exposedName : (entry?.tool_name ?? ""),
      // A different tool needs a fresh decision.
      allowWithoutApproval: false,
    });
  };

  return (
    <VStack align="stretch" spacing={4}>
      {catalogError ? (
        <Alert status="error" borderRadius="md">
          <AlertIcon />
          <AlertDescription fontSize="sm">{catalogError}</AlertDescription>
        </Alert>
      ) : null}
      {!isCatalogLoading && !catalogError && bindable.length === 0 ? (
        <Text fontSize="sm" color="ink.500">
          No published tool versions yet. Publish a tool version on the Tools page to bind it.
        </Text>
      ) : null}
      {catalogTruncated ? <ListCutNotice count={catalog.length} what="tool versions" /> : null}
      {bindings.map((binding, index) => {
        const entry = byVersionId.get(binding.toolVersionId);
        const isWrite = entry?.side_effect === "write";
        const toolError = errors[`binding.${binding.key}.tool`];
        const nameError = errors[`binding.${binding.key}.name`];
        const boundElsewhere = binding.toolVersionId && !bindable.some((e) => e.id === binding.toolVersionId);
        return (
          <Box key={binding.key} borderWidth="1px" borderColor="ink.200" borderRadius="md" p={4}>
            <HStack justify="space-between" mb={3}>
              <Text fontSize="sm" fontWeight="600">
                Tool {index + 1}
              </Text>
              <IconButton
                aria-label={`Remove tool ${index + 1}`}
                icon={<DeleteIcon />}
                size="sm"
                variant="ghost"
                onClick={() => onChange(bindings.filter((b) => b.key !== binding.key))}
              />
            </HStack>
            <SimpleGrid columns={{ base: 1, md: 2 }} spacing={3}>
              <FormControl isRequired isInvalid={!!toolError}>
                <FieldLabel>Tool version</FieldLabel>
                <Select
                  value={binding.toolVersionId}
                  onChange={(e) => pickVersion(binding, e.target.value)}
                  placeholder={isCatalogLoading ? "Loading tools..." : "Select a published tool version"}
                  isDisabled={isCatalogLoading}
                >
                  {boundElsewhere ? (
                    <option value={binding.toolVersionId}>
                      {entry ? `${optionLabel(entry)} (${entry.status})` : `Unavailable version ${binding.toolVersionId}`}
                    </option>
                  ) : null}
                  {servers.map(([serverId, serverName]) => (
                    <optgroup key={serverId} label={serverName}>
                      {bindable
                        .filter((e) => e.tool_server_id === serverId)
                        .map((e) => (
                          <option key={e.id} value={e.id}>
                            {optionLabel(e)}
                          </option>
                        ))}
                    </optgroup>
                  ))}
                </Select>
                {toolError ? <FormErrorMessage>{toolError}</FormErrorMessage> : null}
              </FormControl>
              <FormControl isRequired isInvalid={!!nameError}>
                <FieldLabel hint={HINTS.exposedName.tip}>Name the model sees</FieldLabel>
                <Input
                  value={binding.exposedName}
                  onChange={(e) => patch(binding.key, { exposedName: e.target.value.trim() })}
                  maxLength={64}
                  fontFamily="mono"
                  autoComplete="off"
                />
                {nameError ? (
                  <FormErrorMessage>{nameError}</FormErrorMessage>
                ) : (
                  <FieldHint>{HINTS.exposedName.helper}</FieldHint>
                )}
              </FormControl>
            </SimpleGrid>
            {entry ? (
              <HStack spacing={2} mt={3} flexWrap="wrap">
                <SideEffectBadge sideEffect={entry.side_effect} />
                {entry.tool_status !== "active" ? <ToolStatusBadge status={entry.tool_status} /> : null}
                <Text fontSize="xs" color="ink.500">
                  {entry.tool_server_name} · {entry.upstream_name}
                </Text>
              </HStack>
            ) : null}
            {isWrite ? (
              <Box mt={3} p={3} bg="orange.50" borderRadius="md" borderWidth="1px" borderColor="orange.200">
                <Checkbox
                  isChecked={binding.allowWithoutApproval}
                  onChange={(e) => patch(binding.key, { allowWithoutApproval: e.target.checked })}
                  colorScheme="orange"
                  alignItems="flex-start"
                >
                  <Text fontSize="sm">Allow this agent to call this write tool without human approval</Text>
                </Checkbox>
                {!binding.allowWithoutApproval ? (
                  <Text fontSize="xs" color="orange.800" mt={1} ml={6}>
                    This tool can change data. The version can be saved, but not published, until you allow it.
                  </Text>
                ) : null}
              </Box>
            ) : null}
            {binding.argConstraints ? (
              <Text fontSize="xs" color="ink.500" mt={2}>
                Fixed arguments set through the API are kept: {Object.keys(binding.argConstraints).join(", ") || "none"}.
              </Text>
            ) : null}
          </Box>
        );
      })}
      <Box>
        <Button
          size="sm"
          variant="outline"
          leftIcon={<AddIcon />}
          onClick={() =>
            onChange([
              ...bindings,
              { key: newBindingKey(), toolVersionId: "", exposedName: "", allowWithoutApproval: false, argConstraints: null },
            ])
          }
        >
          Add tool
        </Button>
      </Box>
    </VStack>
  );
}

type SkillsEditorProps = {
  skills: SkillDraft[];
  onChange: (skills: SkillDraft[]) => void;
  errors: AgentFormErrors;
};

/** Pick skills from the Skills page. Only skills with a published version can be bound. */
function SkillsEditor({ skills, onChange, errors }: Readonly<SkillsEditorProps>) {
  const skillsQuery = useQuery({ queryKey: skillsKeys.list("all"), queryFn: () => listSkills("all") });
  const available = (skillsQuery.data?.items ?? []).filter((s) => s.latest_published_version !== null);
  const byId = new Map(available.map((s) => [s.id, s]));

  return (
    <VStack align="stretch" spacing={4}>
      {skillsQuery.isError ? (
        <Alert status="error" borderRadius="md">
          <AlertIcon />
          <AlertDescription fontSize="sm">Could not load skills.</AlertDescription>
        </Alert>
      ) : null}
      {!skillsQuery.isLoading && !skillsQuery.isError && available.length === 0 ? (
        <Text fontSize="sm" color="ink.500">
          No published skills yet. Upload a skill on the Skills page and publish a version to add it.
        </Text>
      ) : null}
      {skillsQuery.data?.truncated ? (
        <ListCutNotice count={skillsQuery.data.items.length} what="skills" />
      ) : null}
      {skills.map((draft, index) => {
        const skill = byId.get(draft.skillId);
        const error = errors[`skill.${draft.key}`];
        // A skill already picked in another row is not offered again.
        const takenElsewhere = new Set(skills.filter((d) => d.key !== draft.key).map((d) => d.skillId));
        return (
          <Box key={draft.key} borderWidth="1px" borderColor="ink.200" borderRadius="md" p={4}>
            <HStack justify="space-between" mb={3}>
              <Text fontSize="sm" fontWeight="600">
                Skill {index + 1}
              </Text>
              <IconButton
                aria-label={`Remove skill ${index + 1}`}
                icon={<DeleteIcon />}
                size="sm"
                variant="ghost"
                onClick={() => onChange(skills.filter((d) => d.key !== draft.key))}
              />
            </HStack>
            <FormControl isRequired isInvalid={!!error}>
              <FieldLabel>Skill</FieldLabel>
              <Select
                value={draft.skillId}
                onChange={(e) =>
                  onChange(
                    skills.map((d) =>
                      d.key === draft.key ? { key: d.key, skillId: e.target.value } : d,
                    ),
                  )
                }
                placeholder={skillsQuery.isLoading ? "Loading skills..." : "Select a skill"}
                isDisabled={skillsQuery.isLoading}
              >
                {draft.skillId && !skill && !skillsQuery.isLoading ? (
                  <option value={draft.skillId}>Unavailable skill</option>
                ) : null}
                {available
                  .filter((s) => !takenElsewhere.has(s.id))
                  .map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name}
                    </option>
                  ))}
              </Select>
              {error ? <FormErrorMessage>{error}</FormErrorMessage> : null}
              {skill && draft.version === undefined ? (
                <FieldHint mt={2}>
                  {`Follows the latest published version (v${skill.latest_published_version}); publishing the agent pins it.`}
                </FieldHint>
              ) : null}
              {skill && draft.version !== undefined ? (
                <HStack mt={2} spacing={2} align="baseline" flexWrap="wrap">
                  <FieldHint>
                    {skill.latest_published_version !== null && skill.latest_published_version !== draft.version
                      ? `Pinned to v${draft.version}; the latest published version is v${skill.latest_published_version}.`
                      : `Pinned to v${draft.version}.`}
                  </FieldHint>
                  <Button
                    size="xs"
                    variant="link"
                    colorScheme="blue"
                    onClick={() =>
                      onChange(skills.map((d) => (d.key === draft.key ? { key: d.key, skillId: d.skillId } : d)))
                    }
                  >
                    Use latest version
                  </Button>
                </HStack>
              ) : null}
            </FormControl>
          </Box>
        );
      })}
      <Box>
        <Button
          size="sm"
          variant="outline"
          leftIcon={<AddIcon />}
          isDisabled={skills.length >= available.length}
          onClick={() => onChange([...skills, { key: newSkillKey(), skillId: "" }])}
        >
          Add skill
        </Button>
      </Box>
    </VStack>
  );
}

type AgentVersionFieldsProps = {
  form: AgentFormState;
  onChange: (next: AgentFormState) => void;
  errors: AgentFormErrors;
  showName: boolean;
  services: LLMServiceDetailsResponse[];
  isServicesLoading: boolean;
  servicesError: string | null;
  catalog: BindableToolVersion[];
  byVersionId: ReadonlyMap<string, BindableToolVersion>;
  isCatalogLoading: boolean;
  catalogError: string | null;
  catalogTruncated: boolean;
};

export default function AgentVersionFields({
  form,
  onChange,
  errors,
  showName,
  services,
  isServicesLoading,
  servicesError,
  catalog,
  byVersionId,
  isCatalogLoading,
  catalogError,
  catalogTruncated,
}: Readonly<AgentVersionFieldsProps>) {
  const set = <K extends keyof AgentFormState>(key: K, value: AgentFormState[K]) =>
    onChange({ ...form, [key]: value });
  const setLimit = (key: LimitKey, value: string) => onChange({ ...form, limits: { ...form.limits, [key]: value } });
  const modelKnown = services.some((s) => s.service_id === form.modelServiceId);

  return (
    <VStack align="stretch" spacing={5}>
      <FormSection title="Agent">
        {showName ? (
          <FormControl isRequired isInvalid={!!errors.name}>
            <FieldLabel hint={HINTS.name.tip}>Name</FieldLabel>
            <Input
              value={form.name}
              onChange={(e) => set("name", e.target.value.trim())}
              placeholder={HINTS.name.placeholder}
              maxLength={64}
              autoComplete="off"
            />
            {errors.name ? <FormErrorMessage>{errors.name}</FormErrorMessage> : <FieldHint>{HINTS.name.helper}</FieldHint>}
          </FormControl>
        ) : null}
        <FormControl isRequired isInvalid={!!errors.modelServiceId}>
          <FieldLabel hint={HINTS.model.tip}>Model</FieldLabel>
          <Select
            value={form.modelServiceId}
            onChange={(e) => set("modelServiceId", e.target.value)}
            placeholder={isServicesLoading ? "Loading models..." : "Select an LLM service"}
            isDisabled={isServicesLoading}
          >
            {form.modelServiceId && !modelKnown && !isServicesLoading ? (
              <option value={form.modelServiceId}>{`${form.modelServiceId} (not in published LLM services)`}</option>
            ) : null}
            {services.map((s) => (
              <option key={s.service_id} value={s.service_id}>
                {s.name || s.service_id}
              </option>
            ))}
          </Select>
          {errors.modelServiceId ? <FormErrorMessage>{errors.modelServiceId}</FormErrorMessage> : null}
          {servicesError ? <FieldHint tone="error">{servicesError}</FieldHint> : null}
        </FormControl>
        <FormControl isRequired isInvalid={!!errors.instructions}>
          <FieldLabel hint={HINTS.instructions.tip}>Instructions</FieldLabel>
          <Textarea
            value={form.instructions}
            onChange={(e) => set("instructions", e.target.value)}
            rows={8}
            placeholder="You help users look up their usage. Be concise."
          />
          {errors.instructions ? (
            <FormErrorMessage>{errors.instructions}</FormErrorMessage>
          ) : (
            <FieldHint>{HINTS.instructions.helper}</FieldHint>
          )}
        </FormControl>
      </FormSection>

      <FormSection title="Model settings">
        <SimpleGrid columns={{ base: 1, md: 2 }} spacing={3}>
          <FormControl isRequired isInvalid={!!errors.temperature}>
            <FieldLabel hint={HINTS.temperature.tip}>Temperature</FieldLabel>
            <NumberInput
              min={0}
              max={2}
              step={0.1}
              precision={2}
              clampValueOnBlur={false}
              value={form.temperature}
              onChange={(v) => set("temperature", v)}
            >
              <NumberInputField />
            </NumberInput>
            {errors.temperature ? <FormErrorMessage>{errors.temperature}</FormErrorMessage> : null}
          </FormControl>
          <FormControl isRequired isInvalid={!!errors.maxTokens}>
            <FieldLabel hint={HINTS.maxTokens.tip}>Max tokens per response</FieldLabel>
            <NumberInput min={1} step={1} clampValueOnBlur={false} value={form.maxTokens} onChange={(v) => set("maxTokens", v)}>
              <NumberInputField />
            </NumberInput>
            {errors.maxTokens ? <FormErrorMessage>{errors.maxTokens}</FormErrorMessage> : null}
          </FormControl>
        </SimpleGrid>
        <FormControl display="flex" alignItems="center" gap={3}>
          <Switch
            id="agent-parallel-tool-calls"
            isChecked={form.parallelToolCalls}
            onChange={(e) => set("parallelToolCalls", e.target.checked)}
          />
          <FieldLabel hint={HINTS.parallelToolCalls.tip} formLabelProps={{ htmlFor: "agent-parallel-tool-calls", mb: 0 }}>
            Parallel tool calls
          </FieldLabel>
        </FormControl>
      </FormSection>

      <FormSection title="Limits" description="A run that reaches a limit ends as failed with the matching error code.">
        <SimpleGrid columns={{ base: 1, md: 2 }} spacing={3}>
          {LIMIT_FIELDS.map((field) => {
            const error = errors[`limits.${field.key}`];
            const maximum = PLATFORM_LIMIT_MAXIMA[field.key];
            let feedback: React.ReactNode = null;
            if (error) feedback = <FormErrorMessage>{error}</FormErrorMessage>;
            else if (maximum !== undefined) {
              feedback = <FieldHint>{`Platform maximum ${maximum.toLocaleString("en-US")}`}</FieldHint>;
            }
            return (
              <FormControl key={field.key} isRequired isInvalid={!!error}>
                <FieldLabel hint={LIMIT_HINTS[field.hintKey]?.tip}>{field.label}</FieldLabel>
                <NumberInput
                  min={field.min}
                  max={maximum}
                  step={1}
                  clampValueOnBlur={false}
                  keepWithinRange={false}
                  value={form.limits[field.key]}
                  onChange={(v) => setLimit(field.key, v)}
                >
                  <NumberInputField />
                </NumberInput>
                {feedback}
              </FormControl>
            );
          })}
        </SimpleGrid>
      </FormSection>

      <FormSection
        title="Tools"
        description="Bind published tool versions. The agent can call only the tools listed here."
      >
        <BindingsEditor
          bindings={form.bindings}
          onChange={(bindings) => set("bindings", bindings)}
          catalog={catalog}
          byVersionId={byVersionId}
          isCatalogLoading={isCatalogLoading}
          catalogError={catalogError}
          catalogTruncated={catalogTruncated}
          errors={errors}
        />
      </FormSection>

      <FormSection title="Skills" description="Add skills from the Skills page. The agent can follow the skills listed here.">
        <SkillsEditor skills={form.skills} onChange={(skills) => set("skills", skills)} errors={errors} />
      </FormSection>
    </VStack>
  );
}
