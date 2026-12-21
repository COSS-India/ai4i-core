import { Box, HStack, SimpleGrid, Text, VStack } from "@chakra-ui/react";
import React from "react";
import FormSection from "../common/FormSection";
import ReadOnlyField from "../common/ReadOnlyField";
import { JsonBlock, ShortHash, SideEffectBadge, StatusBadge, ToolStatusBadge } from "../agentic/agenticDisplay";
import type { AgentVersionItem, BindableToolVersion } from "../../services/agentRegistryService";
import { EMPTY_VALUE, fmtDate } from "../../utils/valueFormatters";
import { LIMIT_FIELDS } from "./agentForm";

function rec(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function show(value: unknown): string {
  if (typeof value === "number") return value.toLocaleString("en-US");
  if (typeof value === "boolean") return value ? "On" : "Off";
  if (typeof value === "string" && value) return value;
  return EMPTY_VALUE;
}

type AgentVersionViewProps = {
  version: AgentVersionItem;
  modelName: string | undefined;
  byVersionId: ReadonlyMap<string, BindableToolVersion>;
};

/** Read-only view of an agent version (published versions can't change). */
export default function AgentVersionView({ version, modelName, byVersionId }: Readonly<AgentVersionViewProps>) {
  const spec = rec(version.spec);
  const llm = rec(spec.llm);
  const limits = rec(spec.limits);
  const outputSchema = rec(spec.output).json_schema;

  return (
    <VStack align="stretch" spacing={5}>
      <FormSection title="Version">
        <SimpleGrid columns={{ base: 1, md: 3 }} spacing={4}>
          <ReadOnlyField label="Status">
            <StatusBadge status={version.status} />
          </ReadOnlyField>
          <ReadOnlyField label="Published">{version.published_at ? fmtDate(version.published_at) : "Not published"}</ReadOnlyField>
          <ReadOnlyField label="Spec hash">
            <ShortHash value={version.spec_hash} />
          </ReadOnlyField>
          <ReadOnlyField label="Model" fullWidth>
            {modelName ? `${modelName} (${version.model_service_id})` : version.model_service_id}
          </ReadOnlyField>
        </SimpleGrid>
        <ReadOnlyField label="Instructions">
          <Text
            fontSize="sm"
            whiteSpace="pre-wrap"
            wordBreak="break-word"
            color={version.spec === null ? "ink.500" : undefined}
          >
            {version.spec === null ? "Visible to the institution that owns this agent." : show(spec.instructions)}
          </Text>
        </ReadOnlyField>
      </FormSection>
      {version.spec === null ? null : (
        <>
          <FormSection title="Model settings">
            <SimpleGrid columns={{ base: 1, md: 3 }} spacing={4}>
              <ReadOnlyField label="Temperature">{show(llm.temperature)}</ReadOnlyField>
              <ReadOnlyField label="Max tokens per response">{show(llm.max_tokens)}</ReadOnlyField>
              <ReadOnlyField label="Parallel tool calls">{show(llm.parallel_tool_calls)}</ReadOnlyField>
            </SimpleGrid>
          </FormSection>
          <FormSection title="Limits">
            <SimpleGrid columns={{ base: 1, md: 3 }} spacing={4}>
              {LIMIT_FIELDS.map((f) => (
                <ReadOnlyField key={f.key} label={f.label}>
                  {show(limits[f.key])}
                </ReadOnlyField>
              ))}
            </SimpleGrid>
          </FormSection>
          {outputSchema ? (
            <FormSection title="Output schema">
              <JsonBlock value={outputSchema} label="Output JSON schema" />
            </FormSection>
          ) : null}
        </>
      )}
      <FormSection title="Tools">
        {version.bindings.length === 0 ? (
          <Text fontSize="sm" color="ink.500">
            No tools bound.
          </Text>
        ) : (
          version.bindings.map((b) => {
            const entry = b.tool_version_id ? byVersionId.get(b.tool_version_id) : undefined;
            return (
              <Box key={b.exposed_name} borderWidth="1px" borderColor="ink.200" borderRadius="md" p={3}>
                <HStack spacing={2} flexWrap="wrap">
                  <Text fontSize="sm" fontWeight="600" fontFamily="mono">
                    {b.exposed_name}
                  </Text>
                  {entry ? <SideEffectBadge sideEffect={entry.side_effect} /> : null}
                  {entry && entry.tool_status !== "active" ? <ToolStatusBadge status={entry.tool_status} /> : null}
                  {entry && entry.status !== "published" ? <StatusBadge status={entry.status} /> : null}
                </HStack>
                {b.tool_version_id ? (
                  <Text fontSize="xs" color="ink.500" mt={1}>
                    {entry
                      ? `${entry.tool_server_name} · ${entry.tool_name} v${entry.version}`
                      : `Tool version ${b.tool_version_id}`}
                  </Text>
                ) : null}
                {b.approval_mode === "never" ? (
                  <Text fontSize="xs" color="orange.700" mt={1}>
                    Runs without human approval.
                  </Text>
                ) : null}
                {b.arg_constraints ? (
                  <Box mt={2}>
                    <Text fontSize="xs" color="ink.500" mb={1}>
                      Fixed arguments
                    </Text>
                    <JsonBlock value={b.arg_constraints} label={`Fixed arguments of ${b.exposed_name}`} maxH="160px" />
                  </Box>
                ) : null}
              </Box>
            );
          })
        )}
      </FormSection>
      <FormSection title="Skills">
        {version.skills.length === 0 ? (
          <Text fontSize="sm" color="ink.500">
            No skills added.
          </Text>
        ) : (
          version.skills.map((s) => (
            <Box key={s.name} borderWidth="1px" borderColor="ink.200" borderRadius="md" p={3}>
              <HStack spacing={2} flexWrap="wrap">
                <Text fontSize="sm" fontWeight="600" fontFamily="mono">
                  {s.name}
                </Text>
                <Text fontSize="xs" color="ink.500">
                  {s.pin_latest ? `Follows the latest published version (now v${s.version})` : `Pinned to v${s.version}`}
                </Text>
              </HStack>
            </Box>
          ))
        )}
      </FormSection>
    </VStack>
  );
}
