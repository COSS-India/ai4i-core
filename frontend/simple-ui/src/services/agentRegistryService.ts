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
  toolCredentialResponseSchema,
  toolServerDetailResponseSchema,
  toolServerListResponseSchema,
  toolServerUpdateResponseSchema,
  toolVersionListResponseSchema,
  toolVersionPublishResponseSchema,
  type AgentDetail,
  type AgentItem,
  type AgentListItem,
  type AgentStatus,
  type AgentVersionItem,
  type BindableToolVersion,
  type RefreshData,
  type ToolCapabilityData,
  type ToolCredentialItem,
  type ToolCredentialKind,
  type ToolServerDetail,
  type ToolServerItem,
  type ToolServerListItem,
  type ToolServerStatus,
  type ToolSourceType,
  type ToolVersionItem,
} from "./dto/schemas/agentic";

export type {
  AgentDetail,
  AgentItem,
  AgentListItem,
  AgentStatus,
  AgentVersionItem,
  AgentVersionSummary,
  BindableToolVersion,
  BindingItem,
  RefreshData,
  SkillBindingItem,
  ToolCapabilityData,
  ToolCredentialKind,
  ToolItem,
  ToolServerDetail,
  ToolServerItem,
  ToolServerListItem,
  ToolServerStatus,
  ToolSideEffect,
  ToolSourceType,
  ToolVersionItem,
} from "./dto/schemas/agentic";

const ep = apiEndpoints.agentRegistry;

export const agentRegistryKeys = {
  toolServers: ["tool-servers"] as const,
  toolServer: (id: string) => ["tool-servers", id] as const,
  toolVersions: (toolId: string) => ["tool-versions", toolId] as const,
  toolCatalog: ["tool-catalog"] as const,
  agents: ["agents"] as const,
  agent: (id: string) => ["agents", id] as const,
  agentVersion: (id: string, version: number) => ["agents", id, "versions", version] as const,
};

// ── Tool servers ────────────────────────────────────────────────────────────

export interface ToolServerCreateBody {
  name: string;
  source_type: ToolSourceType;
  /** Required for mcp_remote and openapi; omitted for custom_python. */
  endpoint_url?: string;
  openapi_doc?: Record<string, unknown>;
  /** Python source of the tool module; required for custom_python only. */
  python_code?: string;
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
 * Every tool version the tenant can see (its own and global), each with its
 * tool and server, in one call. Covers the binding picker (published ones) and
 * the names of versions already bound (any status).
 */
export async function listBindableToolVersions(): Promise<BindableToolVersion[]> {
  const response = await apiClient.get(ep.toolVersionsCatalog);
  return bindableToolVersionListResponseSchema.parse(response.data).data.items;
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

export async function listAgents(): Promise<AgentListItem[]> {
  const response = await apiClient.get(ep.agents);
  return agentListResponseSchema.parse(response.data).data.items;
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
