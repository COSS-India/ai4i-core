import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import {
  agentRegistryKeys,
  getAgent,
  getRegistryLimits,
  type LimitsScope,
  listTools,
  type ToolCatalogItem,
} from "../services/agentRegistryService";
import { listLLMServices } from "../services/llmService";

const EMPTY_CATALOG: ToolCatalogItem[] = [];

/**
 * Every tool the institution can bind, for the binding picker and bound-tool
 * names: its own and global ones (any status; an agent is reviewed with
 * published ones only) and other institutions' published shared ones.
 */
export function useToolCatalog(enabled = true) {
  const query = useQuery({
    queryKey: agentRegistryKeys.tools("all"),
    queryFn: () => listTools("all"),
    staleTime: 60 * 1000,
    enabled,
  });
  const entries = query.data?.items ?? EMPTY_CATALOG;
  const byToolId = useMemo(() => new Map(entries.map((entry) => [entry.id, entry])), [entries]);
  return { query, entries, byToolId, truncated: query.data?.truncated ?? false };
}

/** Published LLM services; an agent's model_service_id is one of their service ids. */
export function useLlmServices() {
  const query = useQuery({
    queryKey: ["llm-services", "agents"],
    queryFn: listLLMServices,
    staleTime: 5 * 60 * 1000,
  });
  const nameById = useMemo(
    () => new Map((query.data ?? []).map((s) => [s.service_id, s.name || s.service_id])),
    [query.data],
  );
  return { query, services: query.data ?? [], nameById };
}

export function useAgentDetail(agentId: string) {
  return useQuery({
    queryKey: agentRegistryKeys.agent(agentId),
    queryFn: () => getAgent(agentId),
    enabled: Boolean(agentId),
    staleTime: 30 * 1000,
  });
}

/** Highest published version number, or null. */
export function latestPublishedVersion(
  versions: readonly { version: number; status: string }[] | undefined,
): number | null {
  const published = (versions ?? []).filter((v) => v.status === "published").map((v) => v.version);
  return published.length ? Math.max(...published) : null;
}

/**
 * The platform's registry limits. They change only with a deployment. ``scope`` is the
 * page's area, so the request needs the permission the page already has.
 */
export function useRegistryLimits(scope: LimitsScope) {
  return useQuery({
    queryKey: agentRegistryKeys.limits(scope),
    queryFn: () => getRegistryLimits(scope),
    staleTime: 30 * 60 * 1000,
  });
}
