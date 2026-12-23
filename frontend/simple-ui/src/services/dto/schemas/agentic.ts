import { z } from "zod";

/**
 * Agentic framework response shapes.
 * Registry (harness-service `app/registry/schemas/{tool,agent,skill}.py`) uses the
 * `{ success, data, meta }` envelope. Runs (harness-service `app/schemas.py`)
 * are not enveloped.
 */

const jsonObject = z.record(z.string(), z.unknown());

const messageMetaSchema = z.object({ message: z.string() }).passthrough().optional();

// ── Tool registry ───────────────────────────────────────────────────────────

export const toolSourceTypeSchema = z.enum(["mcp_remote", "openapi"]);
export const toolServerStatusSchema = z.enum(["active", "suspended", "retired"]);
/**
 * A tool version's status: draft → (test, review) → published or review_failed;
 * published → deprecated (still runs for agents pinned to it) → retired. Never back to draft:
 * a change is a new version.
 */
export const toolStatusSchema = z.enum(["draft", "review_failed", "published", "deprecated", "retired"]);
export const toolSideEffectSchema = z.enum(["read", "write"]);
/** How the API key is written in its header: as entered (null), "Bearer <key>" or "Basic base64(user:password)". */
export const authSchemeSchema = z.enum(["Bearer", "Basic"]);
/** `public`: every institution can find and use it once something of it is published. */
export const visibilitySchema = z.enum(["private", "public"]);
/**
 * Registry list filter: the caller's institution's, everything else it can see,
 * both, or (adopter admin only) every institution's, private ones included.
 */
export type OwnerFilter = "mine" | "shared" | "all" | "every";

/**
 * Which API keys exist for the caller: its institution's own, the server's default, and the
 * owner's when the owner shares it with other institutions.
 */
export const credentialStateSchema = z.object({ own: z.boolean(), default: z.boolean(), owner: z.boolean() });

/** A tool as listed on its server: its newest version, and the newest published one. */
export const toolItemSchema = z.object({
  id: z.string(),
  name: z.string(),
  upstream_name: z.string(),
  description: z.string(),
  side_effect: toolSideEffectSchema,
  version: z.number().int(),
  status: toolStatusSchema,
  published_version: z.number().int().nullable(),
  has_output_schema: z.boolean(),
  published_at: z.string().nullable(),
  /** Set while the server no longer lists the tool: none of its versions is called. */
  removed_at: z.string().nullish(),
});

export const toolServerItemSchema = z.object({
  id: z.string(),
  tenant_id: z.number().int().nullable(),
  name: z.string(),
  source_type: toolSourceTypeSchema,
  /** Goes up whenever the server's settings or a tool's definition change. */
  version: z.number().int(),
  endpoint_url: z.string(),
  protocol_version: z.string().nullable(),
  /** Header that carries the API key; null when the server takes none. */
  auth_header: z.string().nullable(),
  auth_scheme: authSchemeSchema.nullable(),
  visibility: visibilitySchema,
  status: toolServerStatusSchema,
  /** Other institutions' calls use the owner's key when they have none of their own. */
  share_key: z.boolean(),
  /** False for another institution's server: read-only. */
  owned: z.boolean(),
  created_at: z.string(),
  updated_at: z.string(),
});

export const toolServerListItemSchema = toolServerItemSchema.extend({
  tool_count: z.number().int(),
  published_count: z.number().int(),
  draft_count: z.number().int(),
});

export const toolServerDetailSchema = toolServerItemSchema.extend({
  openapi_doc: jsonObject.nullable(),
  credential: credentialStateSchema,
  /** Another institution's server lists its published tools only. */
  tools: z.array(toolItemSchema),
});

export const toolServerRefSchema = z.object({
  id: z.string(),
  name: z.string(),
  source_type: toolSourceTypeSchema,
  endpoint_url: z.string(),
  auth_header: z.string().nullable(),
  auth_scheme: authSchemeSchema.nullable(),
  visibility: visibilitySchema,
  /** Only an active server's tools can be called, whatever their own status. */
  status: toolServerStatusSchema,
  share_key: z.boolean(),
});

/** One version of a tool: its definition, limits and review. */
export const toolVersionDetailSchema = z.object({
  version: z.number().int(),
  status: toolStatusSchema,
  upstream_name: z.string(),
  description: z.string(),
  input_schema: jsonObject,
  /** Required to publish: every result is checked against it. */
  output_schema: jsonObject.nullable(),
  http_binding: jsonObject.nullable(),
  side_effect: toolSideEffectSchema,
  definition_hash: z.string(),
  timeout_ms: z.number().int(),
  max_output_bytes: z.number().int(),
  review_comment: z.string().nullable(),
  reviewed_by: z.string().nullable(),
  reviewed_at: z.string().nullable(),
  published_at: z.string().nullable(),
  published_by: z.string().nullable(),
  created_at: z.string(),
  updated_at: z.string(),
});

/** A tool with its versions, newest first; another institution sees the published and deprecated ones. */
export const toolDetailSchema = z.object({
  id: z.string(),
  tenant_id: z.number().int().nullable(),
  name: z.string(),
  owned: z.boolean(),
  tool_server: toolServerRefSchema,
  versions: z.array(toolVersionDetailSchema),
  /** Set while the server no longer lists the tool: none of its versions is called. */
  removed_at: z.string().nullish(),
  created_at: z.string(),
  updated_at: z.string(),
});

/**
 * `GET /tools` row: the newest version (another institution: newest published) and the newest
 * published one. `owned` is false for another institution's shared tool.
 */
export const toolCatalogItemSchema = z.object({
  id: z.string(),
  tenant_id: z.number().int().nullable(),
  name: z.string(),
  version: z.number().int(),
  status: toolStatusSchema,
  published_version: z.number().int().nullable(),
  owned: z.boolean(),
  tool_server: toolServerRefSchema,
  description: z.string(),
  side_effect: toolSideEffectSchema,
  input_schema: jsonObject,
  has_output_schema: z.boolean(),
  published_at: z.string().nullable(),
  /** Set while the server no longer lists the tool: none of its versions is called. */
  removed_at: z.string().nullish(),
});

/** One test call: the gateway's answer plus the output-schema check. */
export const testCallResultSchema = z.object({
  status: z.enum(["ok", "error"]),
  content: z.string(),
  truncated: z.boolean(),
  error_code: z.string().nullable(),
  latency_ms: z.number().int(),
  /** Where the output breaks the output schema; empty when it matches. */
  output_errors: z.array(z.string()),
});

export const toolTestItemSchema = z.object({
  id: z.string(),
  tool_id: z.string(),
  version: z.number().int(),
  definition_hash: z.string(),
  /** False once the version's definition changed after this test. */
  current: z.boolean(),
  arguments: jsonObject,
  passed: z.boolean(),
  /** Why it failed; null when it passed. */
  error_code: z.string().nullable(),
  /** The output: only in the answer to the test call, never stored. */
  result: testCallResultSchema.nullable(),
  tested_by: z.string().nullable(),
  tested_at: z.string(),
});

export const refreshDataSchema = z.object({
  server: toolServerDetailSchema,
  changes: z.array(
    z.object({
      tool_id: z.string(),
      name: z.string(),
      /** added: version 1; changed: the new or updated draft version; removed: none (its versions are retired). */
      version: z.number().int().nullable(),
      change: z.enum(["added", "changed", "removed", "restored"]),
    }),
  ),
});

export const toolCapabilityDataSchema = z.object({
  model_id: z.string(),
  supports_tools: z.boolean(),
  supports_parallel_tool_calls: z.boolean(),
});

const envelope = <T extends z.ZodTypeAny>(data: T) =>
  z.object({ success: z.boolean(), data, meta: messageMetaSchema });

export const toolServerListResponseSchema = envelope(z.object({ items: z.array(toolServerListItemSchema) }));
export const toolServerDetailResponseSchema = envelope(toolServerDetailSchema);
export const toolServerUpdateResponseSchema = envelope(toolServerItemSchema);
export const credentialStateResponseSchema = envelope(credentialStateSchema);
export const refreshResponseSchema = envelope(refreshDataSchema);
export const toolCatalogListResponseSchema = envelope(
  z.object({ items: z.array(toolCatalogItemSchema), truncated: z.boolean() }),
);
export const toolDetailResponseSchema = envelope(toolDetailSchema);
export const toolTestResponseSchema = envelope(toolTestItemSchema);
export const toolTestListResponseSchema = envelope(z.object({ items: z.array(toolTestItemSchema) }));
export const visibilityResponseSchema = envelope(z.object({ id: z.string(), visibility: visibilitySchema }));
export const toolCapabilityResponseSchema = envelope(toolCapabilityDataSchema);

// ── Skill registry ──────────────────────────────────────────────────────────

export const skillStatusSchema = z.enum(["active", "retired"]);
export const skillVersionStatusSchema = z.enum(["draft", "review_failed", "published", "deprecated", "retired"]);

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

/** A bound tool version. Only `exposed_name` is set for another institution's shared agent. */
export const bindingItemSchema = z.object({
  exposed_name: z.string(),
  tool_id: z.string().nullable(),
  tool_name: z.string().nullable(),
  tool_version_id: z.string().nullable(),
  version: z.number().int().nullable(),
  /** The bound version's status. */
  status: z.string().nullable(),
  /** True while the binding follows the tool's latest published version; publishing the agent pins it. */
  pin_latest: z.boolean(),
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
  /** draft, review_failed, published, deprecated or retired. */
  status: z.string(),
  spec_hash: z.string().nullable(),
  published_at: z.string().nullable(),
  review_comment: z.string().nullable(),
  reviewed_by: z.string().nullable(),
  reviewed_at: z.string().nullable(),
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

export const agentToolTestResultSchema = z.object({
  exposed_name: z.string(),
  tool_id: z.string(),
  version: z.number().int(),
  passed: z.boolean(),
  /** Set when the tool was called. */
  arguments: jsonObject.nullable(),
  result: testCallResultSchema.nullable(),
  /** Set when it wasn't: why. */
  error_code: z.string().nullable(),
  message: z.string().nullable(),
});

export const agentVersionTestItemSchema = z.object({
  id: z.string(),
  agent_version_id: z.string(),
  spec_hash: z.string(),
  /** False once the version or one of its tools changed after this test. */
  current: z.boolean(),
  passed: z.boolean(),
  results: z.array(agentToolTestResultSchema),
  tested_by: z.string().nullable(),
  tested_at: z.string(),
});

export const agentVersionTestResponseSchema = envelope(agentVersionTestItemSchema);
export const agentVersionTestListResponseSchema = envelope(z.object({ items: z.array(agentVersionTestItemSchema) }));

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
export type ToolStatus = z.infer<typeof toolStatusSchema>;
export type ToolSideEffect = z.infer<typeof toolSideEffectSchema>;
export type AuthScheme = z.infer<typeof authSchemeSchema>;
export type Visibility = z.infer<typeof visibilitySchema>;
export type CredentialState = z.infer<typeof credentialStateSchema>;
export type ToolItem = z.infer<typeof toolItemSchema>;
export type ToolCatalogItem = z.infer<typeof toolCatalogItemSchema>;
export type ToolServerItem = z.infer<typeof toolServerItemSchema>;
export type ToolServerListItem = z.infer<typeof toolServerListItemSchema>;
export type ToolServerDetail = z.infer<typeof toolServerDetailSchema>;
export type ToolDetail = z.infer<typeof toolDetailSchema>;
export type ToolVersionDetail = z.infer<typeof toolVersionDetailSchema>;
export type TestCallResult = z.infer<typeof testCallResultSchema>;
export type ToolTestItem = z.infer<typeof toolTestItemSchema>;
export type AgentToolTestResult = z.infer<typeof agentToolTestResultSchema>;
export type AgentVersionTestItem = z.infer<typeof agentVersionTestItemSchema>;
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
export type RunSummary = z.infer<typeof runSummarySchema>;
export type RunList = z.infer<typeof runListSchema>;
/** A registry list; `truncated` when the server stopped at its row limit (REGISTRY_LIST_LIMIT). */
export type CappedList<T> = { items: T[]; truncated: boolean };

// ── GET /agents/limits ──
const limitRangeSchema = z.object({ min: z.number(), max: z.number(), default: z.number() });
export const registryLimitsSchema = z.object({
  agent: z.object({
    instructions_max_bytes: z.number().int(),
    temperature: z.object({ min: z.number(), max: z.number() }),
    spec_limits: z.record(z.string(), limitRangeSchema),
    max_tools: z.number().int(),
    max_skills: z.number().int(),
  }),
  tool: z.object({
    description_max_bytes: z.number().int(),
    openapi_doc_max_bytes: z.number().int(),
    test_arguments_max_bytes: z.number().int(),
    timeout_ms: limitRangeSchema,
    max_output_bytes: limitRangeSchema,
  }),
  skill: z.object({
    file_max_bytes: z.number().int(),
    content_max_bytes: z.number().int(),
    description_max_chars: z.number().int(),
  }),
  review_comment_max_chars: z.number().int(),
  request_max_bytes: z.number().int(),
});
export const registryLimitsResponseSchema = z.object({ success: z.boolean(), data: registryLimitsSchema });
export type RegistryLimits = z.infer<typeof registryLimitsSchema>;
export type LimitRange = z.infer<typeof limitRangeSchema>;
