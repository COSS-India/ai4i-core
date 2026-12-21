import { z } from "zod";

/**
 * Agentic framework response shapes.
 * Registry (platform-core `app/schemas/agent_registry/{tool,agent}.py`) uses the
 * `{ success, data, meta }` envelope. Runs (harness-service `app/schemas.py`)
 * are not enveloped.
 */

const jsonObject = z.record(z.string(), z.unknown());

const messageMetaSchema = z.object({ message: z.string() }).passthrough().optional();

// ── Tool registry ───────────────────────────────────────────────────────────

export const toolSourceTypeSchema = z.enum(["mcp_remote", "openapi"]);
export const toolServerStatusSchema = z.enum(["active", "suspended", "retired"]);
export const toolCredentialKindSchema = z.enum(["api_key_header", "bearer", "basic"]);
export const toolSideEffectSchema = z.enum(["read", "write"]);
/** `public`: every institution can find and use it once it has a published version. */
export const visibilitySchema = z.enum(["private", "public"]);
/**
 * Registry list filter: the caller's institution's, everything else it can see,
 * both, or (adopter admin only) every institution's, private ones included.
 */
export type OwnerFilter = "mine" | "shared" | "all" | "every";

export const toolItemSchema = z.object({
  id: z.string(),
  tenant_id: z.number().int().nullable(),
  tool_server_id: z.string(),
  name: z.string(),
  status: z.string(),
  visibility: visibilitySchema,
  latest_published_version: z.number().int().nullable(),
});

export const toolServerItemSchema = z.object({
  id: z.string(),
  tenant_id: z.number().int().nullable(),
  name: z.string(),
  source_type: toolSourceTypeSchema,
  endpoint_url: z.string(),
  protocol_version: z.string().nullable(),
  credential_id: z.string().nullable(),
  status: toolServerStatusSchema,
  created_at: z.string(),
  updated_at: z.string(),
});

export const toolServerListItemSchema = toolServerItemSchema.extend({
  tool_count: z.number().int(),
  blocked_count: z.number().int(),
});

export const toolServerDetailSchema = toolServerItemSchema.extend({
  /** False for another institution's server the adopter admin opens: read-only. */
  owned: z.boolean(),
  openapi_doc: jsonObject.nullable(),
  tools: z.array(toolItemSchema),
});

export const toolVersionItemSchema = z.object({
  id: z.string(),
  tool_id: z.string(),
  version: z.number().int(),
  upstream_name: z.string(),
  description: z.string(),
  input_schema: jsonObject,
  output_schema: jsonObject.nullable(),
  http_binding: jsonObject.nullable(),
  side_effect: toolSideEffectSchema,
  definition_hash: z.string(),
  timeout_ms: z.number().int(),
  max_output_bytes: z.number().int(),
  status: z.string(),
  published_at: z.string().nullable(),
  published_by: z.string().nullable(),
  created_at: z.string(),
});

/** `GET /tools` row: one tool with its server. `owned` is false for another institution's public tool. */
export const toolCatalogItemSchema = z.object({
  id: z.string(),
  tenant_id: z.number().int().nullable(),
  name: z.string(),
  status: z.string(),
  visibility: visibilitySchema,
  owned: z.boolean(),
  tool_server: z.object({
    id: z.string(),
    name: z.string(),
    source_type: toolSourceTypeSchema,
    endpoint_url: z.string(),
  }),
  latest_version: z.number().int().nullable(),
  latest_published_version: z.number().int().nullable(),
  description: z.string().nullable(),
  side_effect: toolSideEffectSchema.nullable(),
  /** Set for the caller's own tools only: a tool with a stored credential can't be public. */
  credential_attached: z.boolean().nullable(),
});

/** `GET /tool-versions` row: a tool version with its tool and server. */
export const bindableToolVersionSchema = z.object({
  id: z.string(),
  tool_id: z.string(),
  tool_name: z.string(),
  tool_status: z.string(),
  tool_server_id: z.string(),
  tool_server_name: z.string(),
  tenant_id: z.number().int().nullable(),
  visibility: visibilitySchema,
  owned: z.boolean(),
  version: z.number().int(),
  status: z.string(),
  upstream_name: z.string(),
  side_effect: toolSideEffectSchema,
  description: z.string(),
  input_schema: jsonObject,
});

export const toolCredentialItemSchema = z.object({
  id: z.string(),
  tenant_id: z.number().int().nullable(),
  kind: toolCredentialKindSchema,
  header_name: z.string().nullable(),
  rotated_at: z.string(),
  created_at: z.string(),
});

export const refreshDataSchema = z.object({
  server: toolServerDetailSchema,
  new_versions: z.array(
    z.object({ tool_id: z.string(), name: z.string(), version: z.number().int() }),
  ),
  blocked: z.array(
    z.object({
      tool_id: z.string(),
      name: z.string(),
      reason: z.enum(["definition_changed", "removed_upstream"]),
    }),
  ),
});

export const toolCapabilityDataSchema = z.object({
  model_id: z.string(),
  supports_tools: z.boolean(),
  supports_parallel_tool_calls: z.boolean(),
  tool_call_parser: z.string().nullable(),
});

export const toolServerListResponseSchema = z.object({
  success: z.boolean(),
  data: z.object({ items: z.array(toolServerListItemSchema) }),
});
export const toolServerDetailResponseSchema = z.object({
  success: z.boolean(),
  data: toolServerDetailSchema,
  meta: messageMetaSchema,
});
export const toolServerUpdateResponseSchema = z.object({
  success: z.boolean(),
  data: toolServerItemSchema,
  meta: messageMetaSchema,
});
export const refreshResponseSchema = z.object({
  success: z.boolean(),
  data: refreshDataSchema,
  meta: messageMetaSchema,
});
export const toolVersionListResponseSchema = z.object({
  success: z.boolean(),
  data: z.object({ items: z.array(toolVersionItemSchema) }),
});
export const bindableToolVersionListResponseSchema = z.object({
  success: z.boolean(),
  data: z.object({ items: z.array(bindableToolVersionSchema), truncated: z.boolean() }),
});
export const toolCatalogListResponseSchema = z.object({
  success: z.boolean(),
  data: z.object({ items: z.array(toolCatalogItemSchema), truncated: z.boolean() }),
});
export const visibilityResponseSchema = z.object({
  success: z.boolean(),
  data: z.object({ id: z.string(), visibility: visibilitySchema }),
  meta: messageMetaSchema,
});
/** Publish, deprecate and retire all answer with the version. */
export const toolVersionPublishResponseSchema = z.object({
  success: z.boolean(),
  data: toolVersionItemSchema,
  meta: messageMetaSchema,
});
export const toolCredentialResponseSchema = z.object({
  success: z.boolean(),
  data: toolCredentialItemSchema,
  meta: messageMetaSchema,
});
export const toolCapabilityResponseSchema = z.object({
  success: z.boolean(),
  data: toolCapabilityDataSchema,
  meta: messageMetaSchema,
});

// ── Skill registry ──────────────────────────────────────────────────────────

export const skillStatusSchema = z.enum(["active", "retired"]);
export const skillVersionStatusSchema = z.enum(["draft", "published", "deprecated", "retired"]);

export const skillItemSchema = z.object({
  id: z.string(),
  /** null for a platform-global skill. */
  tenant_id: z.number().int().nullable(),
  name: z.string(),
  status: skillStatusSchema,
  visibility: visibilitySchema,
  created_at: z.string(),
  updated_at: z.string(),
});

/** `GET /skills` row: no content. `owned` is false for a global or another institution's public skill. */
export const skillListItemSchema = skillItemSchema.extend({
  owned: z.boolean(),
  description: z.string().nullable(),
  latest_version: z.number().int().nullable(),
  /** Newest published version: what an agent binds when it names none. */
  latest_published_version: z.number().int().nullable(),
});

/** A version without its content: what `GET /skills/{id}` lists. */
export const skillVersionSummarySchema = z.object({
  id: z.string(),
  skill_id: z.string(),
  version: z.number().int(),
  description: z.string(),
  content_hash: z.string(),
  size_bytes: z.number().int(),
  status: skillVersionStatusSchema,
  published_at: z.string().nullable(),
  published_by: z.string().nullable(),
  created_at: z.string(),
  updated_at: z.string(),
});

export const skillVersionItemSchema = skillVersionSummarySchema.extend({
  /** The instructions, without front matter. */
  content: z.string(),
});

export const skillDetailSchema = skillItemSchema.extend({
  owned: z.boolean(),
  /** Published and deprecated versions only when not `owned`. */
  versions: z.array(skillVersionSummarySchema),
});

export const skillListResponseSchema = z.object({
  success: z.boolean(),
  data: z.object({ items: z.array(skillListItemSchema), truncated: z.boolean() }),
});
export const skillDetailResponseSchema = z.object({
  success: z.boolean(),
  data: skillDetailSchema,
});
export const skillVersionDetailResponseSchema = z.object({
  success: z.boolean(),
  data: skillVersionItemSchema,
});
export const skillCreateResponseSchema = z.object({
  success: z.boolean(),
  data: z.object({ skill: skillItemSchema, version: skillVersionItemSchema }),
  meta: messageMetaSchema,
});
/** New version, publish and deprecate all answer with the version. */
export const skillVersionResponseSchema = z.object({
  success: z.boolean(),
  data: skillVersionItemSchema,
  meta: messageMetaSchema,
});
export const skillDeleteResponseSchema = z.object({
  success: z.boolean(),
  data: skillItemSchema,
  meta: messageMetaSchema,
});

// ── Agent registry ──────────────────────────────────────────────────────────

export const agentStatusSchema = z.enum(["active", "suspended", "retired"]);

/** `tool_version_id` and `arg_constraints` are null for another institution's shared agent. */
export const bindingItemSchema = z.object({
  tool_version_id: z.string().nullable(),
  exposed_name: z.string(),
  approval_mode: z.literal("never").nullable(),
  arg_constraints: jsonObject.nullable(),
});

/** The ids are null for another institution's shared agent. */
export const skillBindingItemSchema = z.object({
  skill_id: z.string().nullable(),
  skill_version_id: z.string().nullable(),
  name: z.string(),
  version: z.number().int(),
  /** True while the binding follows the skill's latest published version; publish pins it. */
  pin_latest: z.boolean(),
});

export const agentVersionSummarySchema = z.object({
  id: z.string(),
  version: z.number().int(),
  status: z.string(),
  spec_hash: z.string().nullable(),
  published_at: z.string().nullable(),
});

export const agentVersionItemSchema = agentVersionSummarySchema.extend({
  agent_id: z.string(),
  /** null for another institution's public agent: its instructions stay with the owner. */
  spec: jsonObject.nullable(),
  model_service_id: z.string(),
  published_by: z.string().nullable(),
  created_at: z.string(),
  updated_at: z.string(),
  bindings: z.array(bindingItemSchema),
  skills: z.array(skillBindingItemSchema).default([]),
});

export const agentItemSchema = z.object({
  id: z.string(),
  tenant_id: z.number().int(),
  name: z.string(),
  status: agentStatusSchema,
  visibility: visibilitySchema,
  created_at: z.string(),
  updated_at: z.string(),
});

/** `owned` is false for another institution's public agent. */
export const agentListItemSchema = agentItemSchema.extend({
  owned: z.boolean(),
  /** Highest published version (what a run without `version` uses), or null. */
  latest_published_version: z.number().int().nullable(),
  /** Model service of that version. */
  model_service_id: z.string().nullable(),
});

export const agentDetailSchema = agentItemSchema.extend({
  owned: z.boolean(),
  /** Published and deprecated versions only when not `owned`. */
  versions: z.array(agentVersionSummarySchema),
});

export const agentListResponseSchema = z.object({
  success: z.boolean(),
  data: z.object({ items: z.array(agentListItemSchema), truncated: z.boolean() }),
});
export const agentDetailResponseSchema = z.object({
  success: z.boolean(),
  data: agentDetailSchema,
});
export const agentCreateResponseSchema = z.object({
  success: z.boolean(),
  data: z.object({ agent: agentItemSchema, version: agentVersionItemSchema }),
  meta: messageMetaSchema,
});
export const agentUpdateResponseSchema = z.object({
  success: z.boolean(),
  data: agentItemSchema,
  meta: messageMetaSchema,
});
export const agentVersionResponseSchema = z.object({
  success: z.boolean(),
  data: agentVersionItemSchema,
  meta: messageMetaSchema,
});

// ── Runs (harness-service, not enveloped) ─────────────────────────────

export const runCreatedSchema = z.object({
  run_id: z.string(),
  thread_id: z.string(),
  status: z.string(),
});

export const runTotalsSchema = z.object({
  input_tokens: z.number().int(),
  output_tokens: z.number().int(),
  tool_calls: z.number().int(),
  steps: z.number().int(),
});

export const runErrorSchema = z
  .object({ code: z.string().optional(), message: z.string().optional() })
  .passthrough();

export const runResponseSchema = z.object({
  run_id: z.string(),
  thread_id: z.string(),
  agent_id: z.string(),
  agent_version_id: z.string(),
  version: z.number().int(),
  status: z.string(),
  totals: runTotalsSchema,
  output: z.unknown().optional(),
  error: runErrorSchema.nullable().optional(),
  trace_id: z.string().nullable().optional(),
  created_at: z.string(),
  started_at: z.string().nullable().optional(),
  ended_at: z.string().nullable().optional(),
});

/** `GET /runs` row: no input or output text. */
export const runSummarySchema = z.object({
  run_id: z.string(),
  thread_id: z.string(),
  agent_id: z.string(),
  version: z.number().int(),
  status: z.string(),
  totals: runTotalsSchema,
  error_code: z.string().nullable(),
  created_at: z.string(),
  ended_at: z.string().nullable(),
});

export const runListSchema = z.object({
  items: z.array(runSummarySchema),
  next_cursor: z.string().nullable(),
});

/** `data` of each SSE event type (written in harness-service `app/agent/nodes/`, `app/agent/events.py` and `repositories/runs.py`). */
export const runStartedEventSchema = z.object({
  run_id: z.string(),
  thread_id: z.string(),
  agent_id: z.string(),
  version: z.number().int(),
});
export const llmStepEventSchema = z.object({
  step: z.number().int(),
  input_tokens: z.number().int(),
  output_tokens: z.number().int(),
  latency_ms: z.number(),
  tool_calls: z.number().int(),
});
export const toolStepEventSchema = z.object({
  tool_call_id: z.string(),
  exposed_name: z.string(),
  status: z.string(),
  error_code: z.string().nullish(),
  latency_ms: z.number().optional(),
});
export const messageDeltaEventSchema = z.object({
  role: z.string(),
  content: z.string(),
});
export const runTerminalEventSchema = z.object({
  run_id: z.string(),
  status: z.string().optional(),
  totals: runTotalsSchema.optional(),
  error: runErrorSchema.optional(),
  output: z.unknown().optional(),
});

export type ToolSourceType = z.infer<typeof toolSourceTypeSchema>;
export type ToolServerStatus = z.infer<typeof toolServerStatusSchema>;
export type ToolCredentialKind = z.infer<typeof toolCredentialKindSchema>;
export type ToolSideEffect = z.infer<typeof toolSideEffectSchema>;
export type Visibility = z.infer<typeof visibilitySchema>;
export type ToolItem = z.infer<typeof toolItemSchema>;
export type ToolCatalogItem = z.infer<typeof toolCatalogItemSchema>;
export type ToolServerItem = z.infer<typeof toolServerItemSchema>;
export type ToolServerListItem = z.infer<typeof toolServerListItemSchema>;
export type BindableToolVersion = z.infer<typeof bindableToolVersionSchema>;
export type ToolServerDetail = z.infer<typeof toolServerDetailSchema>;
export type ToolVersionItem = z.infer<typeof toolVersionItemSchema>;
export type ToolCredentialItem = z.infer<typeof toolCredentialItemSchema>;
export type RefreshData = z.infer<typeof refreshDataSchema>;
export type ToolCapabilityData = z.infer<typeof toolCapabilityDataSchema>;
export type SkillStatus = z.infer<typeof skillStatusSchema>;
export type SkillItem = z.infer<typeof skillItemSchema>;
export type SkillListItem = z.infer<typeof skillListItemSchema>;
export type SkillVersionSummary = z.infer<typeof skillVersionSummarySchema>;
export type SkillVersionItem = z.infer<typeof skillVersionItemSchema>;
export type SkillDetail = z.infer<typeof skillDetailSchema>;
export type SkillBindingItem = z.infer<typeof skillBindingItemSchema>;
export type AgentStatus = z.infer<typeof agentStatusSchema>;
export type BindingItem = z.infer<typeof bindingItemSchema>;
export type AgentVersionSummary = z.infer<typeof agentVersionSummarySchema>;
export type AgentVersionItem = z.infer<typeof agentVersionItemSchema>;
export type AgentItem = z.infer<typeof agentItemSchema>;
export type AgentListItem = z.infer<typeof agentListItemSchema>;
export type AgentDetail = z.infer<typeof agentDetailSchema>;
export type RunCreated = z.infer<typeof runCreatedSchema>;
export type RunTotals = z.infer<typeof runTotalsSchema>;
export type RunResponse = z.infer<typeof runResponseSchema>;
export type RunError = z.infer<typeof runErrorSchema>;
export type RunSummary = z.infer<typeof runSummarySchema>;
export type RunList = z.infer<typeof runListSchema>;
/** A registry list; `truncated` when the server stopped at its row limit (REGISTRY_LIST_LIMIT). */
export type CappedList<T> = { items: T[]; truncated: boolean };
