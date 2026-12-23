import apiClient from "./api";
import { apiEndpoints } from "./apiEndpoints";
import {
  agentCreateResponseSchema,
  agentDetailResponseSchema,
  agentListResponseSchema,
  agentUpdateResponseSchema,
  agentVersionResponseSchema,
  agentVersionTestListResponseSchema,
  agentVersionTestResponseSchema,
  registryLimitsResponseSchema,
  credentialStateResponseSchema,
  refreshResponseSchema,
  toolCapabilityResponseSchema,
  toolCatalogListResponseSchema,
  toolDetailResponseSchema,
  toolServerDetailResponseSchema,
  toolServerListResponseSchema,
  toolServerUpdateResponseSchema,
  toolTestListResponseSchema,
  toolTestResponseSchema,
  visibilityResponseSchema,
  type AgentDetail,
  type AgentItem,
  type AgentListItem,
  type AgentStatus,
  type AgentVersionItem,
  type AgentVersionTestItem,
  type AuthScheme,
  type CappedList,
  type CredentialState,
  type OwnerFilter,
  type RegistryLimits,
  type RefreshData,
  type ToolCapabilityData,
  type ToolCatalogItem,
  type ToolDetail,
  type ToolVersionDetail,
  type ToolServerDetail,
  type ToolServerItem,
  type ToolServerListItem,
  type ToolServerStatus,
  type ToolSourceType,
  type ToolTestItem,
  type Visibility,
} from "./dto/schemas/agentic";

export type {
  AuthScheme,
  AgentDetail,
  AgentItem,
  AgentListItem,
  AgentStatus,
  AgentVersionItem,
  AgentVersionSummary,
  AgentVersionTestItem,
  CappedList,
  CredentialState,
  OwnerFilter,
  LimitRange,
  RefreshData,
  RegistryLimits,
  TestCallResult,
  ToolCapabilityData,
  ToolCatalogItem,
  ToolDetail,
  ToolVersionDetail,
  ToolItem,
  ToolServerDetail,
  ToolServerItem,
  ToolServerListItem,
  ToolServerStatus,
  ToolSourceType,
  ToolTestItem,
  Visibility,
} from "./dto/schemas/agentic";

const ep = apiEndpoints.agentRegistry;

export const agentRegistryKeys = {
  toolServers: ["tool-servers"] as const,
  toolServer: (id: string) => ["tool-servers", id] as const,
  /** Every tool catalog list, whatever its filters. */
  toolLists: ["tools"] as const,
  tools: (owner: OwnerFilter, tenantId?: number) => ["tools", owner, tenantId ?? null] as const,
  tool: (id: string) => ["tool", id] as const,
  toolVersionTests: (id: string, version: number) => ["tool", id, "versions", version, "tests"] as const,
  agents: ["agents"] as const,
  agentList: (owner: OwnerFilter, tenantId?: number) => ["agents", "list", owner, tenantId ?? null] as const,
  agent: (id: string) => ["agents", id] as const,
  agentVersion: (id: string, version: number) => ["agents", id, "versions", version] as const,
  agentVersionTests: (id: string, version: number) => ["agents", id, "versions", version, "tests"] as const,
  limits: ["registry-limits"] as const,
};

/** A review: `approve` publishes (after a passing test); `reject` needs a comment. */
export interface ReviewBody {
  decision: "approve" | "reject";
  comment?: string;
}

// ── Tool servers ────────────────────────────────────────────────────────────

export interface ToolServerCreateBody {
  name: string;
  source_type: ToolSourceType;
  endpoint_url: string;
  openapi_doc?: Record<string, unknown>;
  /** Header the API key is sent in, e.g. X-Api-Key or Authorization. */
  auth_header?: string;
  /** How the key is written in the header; omitted: as entered. */
  auth_scheme?: AuthScheme;
  /** Stored encrypted as the institution's key; never returned. */
  api_key?: string;
  visibility?: Visibility;
}

/** Lifecycle step of an agent version after publish: published → deprecated, deprecated → retired. */
export type VersionStep = "deprecate" | "retire";

export async function listToolServers(): Promise<ToolServerListItem[]> {
  const response = await apiClient.get(ep.toolServers);
  return toolServerListResponseSchema.parse(response.data).data.items;
}

export async function getToolServer(serverId: string): Promise<ToolServerDetail> {
  const response = await apiClient.get(ep.toolServer(serverId));
  return toolServerDetailResponseSchema.parse(response.data).data;
}

/** Registers the server; the platform discovers its tools, each a draft to review. */
export async function createToolServer(body: ToolServerCreateBody): Promise<ToolServerDetail> {
  const response = await apiClient.post(ep.toolServers, body);
  return toolServerDetailResponseSchema.parse(response.data).data;
}

export async function updateToolServer(
  serverId: string,
  body: { status?: ToolServerStatus },
): Promise<ToolServerItem> {
  const response = await apiClient.patch(ep.toolServer(serverId), body);
  return toolServerUpdateResponseSchema.parse(response.data).data;
}

/** Lets other institutions' calls use the owner's stored key when they have none of their own, or stops. */
export async function setToolServerShareKey(serverId: string, shareKey: boolean): Promise<ToolServerItem> {
  const response = await apiClient.patch(ep.toolServerShareKey(serverId), { share_key: shareKey });
  return toolServerUpdateResponseSchema.parse(response.data).data;
}

/**
 * Stores (or replaces) the institution's own API key for a server it can use;
 * `isDefault` (adopter admin, platform-wide servers) sets the key used by
 * institutions without their own.
 */
export async function setToolServerKey(serverId: string, apiKey: string, isDefault = false): Promise<CredentialState> {
  const response = await apiClient.put(ep.toolServerCredential(serverId), { api_key: apiKey, default: isDefault });
  return credentialStateResponseSchema.parse(response.data).data;
}

export async function deleteToolServerKey(serverId: string, isDefault = false): Promise<CredentialState> {
  const response = await apiClient.delete(ep.toolServerCredential(serverId), { params: { default: isDefault } });
  return credentialStateResponseSchema.parse(response.data).data;
}

export async function refreshToolServer(serverId: string): Promise<RefreshData> {
  const response = await apiClient.post(ep.toolServerRefresh(serverId));
  return refreshResponseSchema.parse(response.data).data;
}

// ── Tools ───────────────────────────────────────────────────────────────────

/**
 * The tool catalog, by name: the institution's own and global tools, and
 * other institutions' published tools on public servers. `owner` "every"
 * (adopter admin) lists every institution's, or `tenantId`'s.
 */
export async function listTools(owner: OwnerFilter, tenantId?: number): Promise<CappedList<ToolCatalogItem>> {
  const response = await apiClient.get(ep.tools, { params: { owner, tenant_id: tenantId } });
  return toolCatalogListResponseSchema.parse(response.data).data;
}

export async function getTool(toolId: string): Promise<ToolDetail> {
  const response = await apiClient.get(ep.tool(toolId));
  return toolDetailResponseSchema.parse(response.data).data;
}

/** A new draft version copied from `fromVersion`; refused while the tool has a version in review. */
export async function createToolVersion(toolId: string, fromVersion: number): Promise<ToolDetail> {
  const response = await apiClient.post(ep.toolVersions(toolId), { from_version: fromVersion });
  return toolDetailResponseSchema.parse(response.data).data;
}

/** A draft or failed version's output schema or limits; a new output schema returns a failed version to draft. */
export async function updateToolVersion(
  toolId: string,
  version: number,
  body: { output_schema?: Record<string, unknown> | null; timeout_ms?: number; max_output_bytes?: number },
): Promise<ToolDetail> {
  const response = await apiClient.patch(ep.toolVersion(toolId, version), body);
  return toolDetailResponseSchema.parse(response.data).data;
}

/** One test call with `args`; the arguments and the verdict are stored, the output is in the answer only. */
export async function testToolVersion(toolId: string, version: number, args: Record<string, unknown>): Promise<ToolTestItem> {
  const response = await apiClient.post(ep.toolVersionTests(toolId, version), { arguments: args });
  return toolTestResponseSchema.parse(response.data).data;
}

export async function listToolVersionTests(toolId: string, version: number): Promise<ToolTestItem[]> {
  const response = await apiClient.get(ep.toolVersionTests(toolId, version));
  return toolTestListResponseSchema.parse(response.data).data.items;
}

export async function reviewToolVersion(toolId: string, version: number, body: ReviewBody): Promise<ToolDetail> {
  const response = await apiClient.post(ep.toolVersionReview(toolId, version), body);
  return toolDetailResponseSchema.parse(response.data).data;
}

/** published → deprecated (agents pinned to it keep running), deprecated → retired. */
export async function setToolVersionStatus(
  toolId: string,
  version: number,
  status: "deprecated" | "retired",
): Promise<ToolDetail> {
  const response = await apiClient.post(ep.toolVersionStatus(toolId, version), { status });
  return toolDetailResponseSchema.parse(response.data).data;
}

export type VisibilityTarget = "toolServer" | "agent" | "skill";

const VISIBILITY_ENDPOINT: Record<VisibilityTarget, (id: string) => string> = {
  toolServer: ep.toolServerVisibility,
  agent: ep.agentVisibility,
  skill: ep.skillVisibility,
};

/**
 * Share an item with every institution, or stop sharing it. Making a public
 * item private answers 409 CONFIRMATION_REQUIRED (saying what still uses it)
 * until `confirm` is true.
 */
export async function setVisibility(
  target: VisibilityTarget,
  id: string,
  visibility: Visibility,
  confirm = false,
): Promise<Visibility> {
  const response = await apiClient.patch(VISIBILITY_ENDPOINT[target](id), { visibility, confirm });
  return visibilityResponseSchema.parse(response.data).data.visibility;
}

export interface ToolCapabilityBody {
  supports_tools: boolean;
  supports_parallel_tool_calls: boolean;
}

export async function updateModelToolCapability(
  modelId: string,
  body: ToolCapabilityBody,
): Promise<ToolCapabilityData> {
  const response = await apiClient.patch(ep.modelToolCapability(modelId), body);
  return toolCapabilityResponseSchema.parse(response.data).data;
}

// ── Agents ──────────────────────────────────────────────────────────────────

export interface AgentLimits {
  max_steps: number;
  max_tool_calls: number;
  max_input_tokens: number;
  max_output_tokens: number;
  max_wall_clock_s: number;
  max_same_call_repeats: number;
}

export interface AgentSpec {
  instructions: string;
  graph: "react";
  llm: { temperature: number; max_tokens: number; parallel_tool_calls: boolean };
  limits: AgentLimits;
  output: { json_schema: Record<string, unknown> | null };
}

export interface BindingBody {
  tool_id: string;
  /** Omitted: follows the tool's latest published version; publishing the agent pins it. */
  version?: number;
  exposed_name: string;
}

export interface SkillBindingBody {
  skill_id: string;
  /** Omitted: follows the skill's latest published version and is pinned to it on publish. */
  version?: number;
}

export interface AgentVersionBody {
  model_service_id: string;
  spec: AgentSpec;
  bindings: BindingBody[];
  skills: SkillBindingBody[];
}

/**
 * Agents by name: the institution's own and other institutions' public ones
 * (`owner` narrows it; "every", for the adopter admin, is every institution's, or `tenantId`'s).
 */
export async function listAgents(owner: OwnerFilter, tenantId?: number): Promise<CappedList<AgentListItem>> {
  const response = await apiClient.get(ep.agents, { params: { owner, tenant_id: tenantId } });
  return agentListResponseSchema.parse(response.data).data;
}

/** The limits the registry and runtime enforce; the UI checks input against these, never its own copies. */
export async function getRegistryLimits(): Promise<RegistryLimits> {
  const response = await apiClient.get(ep.limits);
  return registryLimitsResponseSchema.parse(response.data).data;
}

export async function getAgent(agentId: string): Promise<AgentDetail> {
  const response = await apiClient.get(ep.agent(agentId));
  return agentDetailResponseSchema.parse(response.data).data;
}

/** Creates the agent and its version 1 as a draft. */
export async function createAgent(
  body: AgentVersionBody & { name: string; visibility?: Visibility },
): Promise<{ agent: AgentItem; version: AgentVersionItem }> {
  const response = await apiClient.post(ep.agents, body);
  return agentCreateResponseSchema.parse(response.data).data;
}

export async function updateAgentStatus(agentId: string, status: AgentStatus): Promise<AgentItem> {
  const response = await apiClient.patch(ep.agent(agentId), { status });
  return agentUpdateResponseSchema.parse(response.data).data;
}

export async function getAgentVersion(agentId: string, version: number): Promise<AgentVersionItem> {
  const response = await apiClient.get(ep.agentVersion(agentId, version));
  return agentVersionResponseSchema.parse(response.data).data;
}

/** Replaces a draft version's model service, spec, bindings and skills. */
export async function updateAgentVersion(
  agentId: string,
  version: number,
  body: AgentVersionBody,
): Promise<AgentVersionItem> {
  const response = await apiClient.put(ep.agentVersion(agentId, version), body);
  return agentVersionResponseSchema.parse(response.data).data;
}

/** New draft copied from `fromVersion`. */
export async function createAgentVersion(agentId: string, fromVersion: number): Promise<AgentVersionItem> {
  const response = await apiClient.post(ep.agentVersions(agentId), { from_version: fromVersion });
  return agentVersionResponseSchema.parse(response.data).data;
}

/**
 * Calls every bound tool once; `args` per exposed name, the rest use their
 * newest passing review test's arguments. Any failing tool fails the test.
 */
export async function testAgentVersion(
  agentId: string,
  version: number,
  args: Record<string, Record<string, unknown>> = {},
): Promise<AgentVersionTestItem> {
  const response = await apiClient.post(ep.agentVersionTests(agentId, version), { arguments: args });
  return agentVersionTestResponseSchema.parse(response.data).data;
}

export async function listAgentVersionTests(agentId: string, version: number): Promise<AgentVersionTestItem[]> {
  const response = await apiClient.get(ep.agentVersionTests(agentId, version));
  return agentVersionTestListResponseSchema.parse(response.data).data.items;
}

/** `approve` publishes the version (after a passing test of it as it is now); `reject` needs a comment. */
export async function reviewAgentVersion(agentId: string, version: number, body: ReviewBody): Promise<AgentVersionItem> {
  const response = await apiClient.post(ep.agentVersionReview(agentId, version), body);
  return agentVersionResponseSchema.parse(response.data).data;
}

export async function stepAgentVersion(agentId: string, version: number, step: VersionStep): Promise<AgentVersionItem> {
  const response = await apiClient.post(ep.agentVersionStep(agentId, version, step));
  return agentVersionResponseSchema.parse(response.data).data;
}
