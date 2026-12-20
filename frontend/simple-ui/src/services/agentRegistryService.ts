import apiClient from "./api";
import { apiEndpoints } from "./apiEndpoints";
import {
  agentCreateResponseSchema,
  agentDetailResponseSchema,
  agentListResponseSchema,
  agentUpdateResponseSchema,
  agentVersionResponseSchema,
  bindableToolVersionListResponseSchema,
  refreshResponseSchema,
  toolCapabilityResponseSchema,
  toolCatalogListResponseSchema,
  toolCredentialResponseSchema,
  toolServerDetailResponseSchema,
  toolServerListResponseSchema,
  toolServerUpdateResponseSchema,
  toolVersionListResponseSchema,
  toolVersionPublishResponseSchema,
  visibilityResponseSchema,
  type AgentDetail,
  type AgentItem,
  type AgentListItem,
  type AgentStatus,
  type AgentVersionItem,
  type BindableToolVersion,
  type OwnerFilter,
  type RefreshData,
  type ToolCapabilityData,
  type ToolCatalogItem,
  type ToolCredentialItem,
  type ToolCredentialKind,
  type ToolServerDetail,
  type ToolServerItem,
  type ToolServerListItem,
  type ToolServerStatus,
  type ToolSourceType,
  type ToolVersionItem,
  type Visibility,
} from "./dto/schemas/agentic";
import { fetchAllPages, PAGE_LIMIT } from "./registryPaging";

export type {
  AgentDetail,
  AgentItem,
  AgentListItem,
  AgentStatus,
  AgentVersionItem,
  AgentVersionSummary,
  BindableToolVersion,
  BindingItem,
  OwnerFilter,
  RefreshData,
  SkillBindingItem,
  ToolCapabilityData,
  ToolCatalogItem,
  ToolCredentialKind,
  ToolItem,
  ToolServerDetail,
  ToolServerItem,
  ToolServerListItem,
  ToolServerStatus,
  ToolSideEffect,
  ToolSourceType,
  ToolVersionItem,
  Visibility,
} from "./dto/schemas/agentic";

const ep = apiEndpoints.agentRegistry;

export const agentRegistryKeys = {
  toolServers: ["tool-servers"] as const,
  toolServer: (id: string) => ["tool-servers", id] as const,
  toolVersions: (toolId: string) => ["tool-versions", toolId] as const,
  toolCatalog: ["tool-catalog"] as const,
  /** Every tool catalog list, whatever its owner filter. */
  toolLists: ["tools"] as const,
  tools: (owner: OwnerFilter, tenantId?: number) => ["tools", owner, tenantId ?? null] as const,
  agents: ["agents"] as const,
  agentList: (owner: OwnerFilter, tenantId?: number) => ["agents", "list", owner, tenantId ?? null] as const,
  agent: (id: string) => ["agents", id] as const,
  agentVersion: (id: string, version: number) => ["agents", id, "versions", version] as const,
};

// ── Tool servers ────────────────────────────────────────────────────────────

export interface ToolServerCreateBody {
  name: string;
  source_type: ToolSourceType;
  endpoint_url: string;
  openapi_doc?: Record<string, unknown>;
  credential_id?: string;
}

/** Lifecycle step after publish: published → deprecated, deprecated → retired. */
export type VersionStep = "deprecate" | "retire";

export async function listToolServers(): Promise<ToolServerListItem[]> {
  const response = await apiClient.get(ep.toolServers);
  return toolServerListResponseSchema.parse(response.data).data.items;
}

export async function getToolServer(serverId: string): Promise<ToolServerDetail> {
  const response = await apiClient.get(ep.toolServer(serverId));
  return toolServerDetailResponseSchema.parse(response.data).data;
}

/** Registers the server; the platform discovers its tools (each a draft version 1). */
export async function createToolServer(body: ToolServerCreateBody): Promise<ToolServerDetail> {
  const response = await apiClient.post(ep.toolServers, body);
  return toolServerDetailResponseSchema.parse(response.data).data;
}

export async function updateToolServerStatus(
  serverId: string,
  status: ToolServerStatus,
): Promise<ToolServerItem> {
  const response = await apiClient.patch(ep.toolServer(serverId), { status });
  return toolServerUpdateResponseSchema.parse(response.data).data;
}

export async function refreshToolServer(serverId: string): Promise<RefreshData> {
  const response = await apiClient.post(ep.toolServerRefresh(serverId));
  return refreshResponseSchema.parse(response.data).data;
}

export async function listToolVersions(toolId: string): Promise<ToolVersionItem[]> {
  const response = await apiClient.get(ep.toolVersions(toolId));
  return toolVersionListResponseSchema.parse(response.data).data.items;
}

export async function publishToolVersion(toolId: string, version: number): Promise<ToolVersionItem> {
  const response = await apiClient.post(ep.toolVersionPublish(toolId, version));
  return toolVersionPublishResponseSchema.parse(response.data).data;
}

export async function stepToolVersion(toolId: string, version: number, step: VersionStep): Promise<ToolVersionItem> {
  const response = await apiClient.post(ep.toolVersionStep(toolId, version, step));
  return toolVersionPublishResponseSchema.parse(response.data).data;
}

/**
 * Every tool version the tenant can bind, each with its tool and server: its
 * own and global ones, and the published versions of other institutions'
 * public tools. Covers the binding picker (published ones) and the names of
 * versions already bound (any status).
 */
export async function listBindableToolVersions(): Promise<BindableToolVersion[]> {
  return fetchAllPages(async (cursor) => {
    const response = await apiClient.get(ep.toolVersionsCatalog, { params: { limit: PAGE_LIMIT, cursor } });
    return bindableToolVersionListResponseSchema.parse(response.data).data;
  });
}

/**
 * The tool catalog: tools with their server's type and endpoint, by name.
 * `owner` "every" (adopter admin) lists every institution's, or `tenantId`'s.
 */
export async function listTools(owner: OwnerFilter, tenantId?: number): Promise<ToolCatalogItem[]> {
  return fetchAllPages(async (cursor) => {
    const response = await apiClient.get(ep.tools, {
      params: { owner, tenant_id: tenantId, limit: PAGE_LIMIT, cursor },
    });
    return toolCatalogListResponseSchema.parse(response.data).data;
  });
}

export type VisibilityTarget = "tool" | "agent" | "skill";

const VISIBILITY_ENDPOINT: Record<VisibilityTarget, (id: string) => string> = {
  tool: ep.toolVisibility,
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

export interface ToolCredentialCreateBody {
  kind: ToolCredentialKind;
  header_name?: string;
  secret: string;
}

/** Write-only: the secret is encrypted server-side and never returned. */
export async function createToolCredential(body: ToolCredentialCreateBody): Promise<ToolCredentialItem> {
  const response = await apiClient.post(ep.toolCredentials, body);
  return toolCredentialResponseSchema.parse(response.data).data;
}

export interface ToolCapabilityBody {
  supports_tools: boolean;
  supports_parallel_tool_calls: boolean;
  tool_call_parser: string | null;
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
  tool_version_id: string;
  exposed_name: string;
  approval_mode?: "never";
  arg_constraints?: Record<string, unknown>;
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
export async function listAgents(owner: OwnerFilter, tenantId?: number): Promise<AgentListItem[]> {
  return fetchAllPages(async (cursor) => {
    const response = await apiClient.get(ep.agents, {
      params: { owner, tenant_id: tenantId, limit: PAGE_LIMIT, cursor },
    });
    return agentListResponseSchema.parse(response.data).data;
  });
}

export async function getAgent(agentId: string): Promise<AgentDetail> {
  const response = await apiClient.get(ep.agent(agentId));
  return agentDetailResponseSchema.parse(response.data).data;
}

/** Creates the agent and its version 1 as a draft. */
export async function createAgent(
  body: AgentVersionBody & { name: string },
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

export async function publishAgentVersion(agentId: string, version: number): Promise<AgentVersionItem> {
  const response = await apiClient.post(ep.agentVersionPublish(agentId, version));
  return agentVersionResponseSchema.parse(response.data).data;
}

export async function stepAgentVersion(agentId: string, version: number, step: VersionStep): Promise<AgentVersionItem> {
  const response = await apiClient.post(ep.agentVersionStep(agentId, version, step));
  return agentVersionResponseSchema.parse(response.data).data;
}
