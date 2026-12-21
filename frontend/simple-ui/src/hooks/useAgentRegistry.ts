import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import {
  agentRegistryKeys,
  getAgent,
  listBindableToolVersions,
  type BindableToolVersion,
} from "../services/agentRegistryService";
import { listLLMServices } from "../services/llmService";

const EMPTY_CATALOG: BindableToolVersion[] = [];

/** Every tool version the tenant can see, for the binding picker and bound-tool names. */
export function useToolCatalog(enabled = true) {
  const query = useQuery({
    queryKey: agentRegistryKeys.toolCatalog,
    queryFn: listBindableToolVersions,
    staleTime: 60 * 1000,
    enabled,
  });
  const entries = query.data?.items ?? EMPTY_CATALOG;
  const byVersionId = useMemo(() => new Map(entries.map((entry) => [entry.id, entry])), [entries]);
  return { query, entries, byVersionId, truncated: query.data?.truncated ?? false };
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
