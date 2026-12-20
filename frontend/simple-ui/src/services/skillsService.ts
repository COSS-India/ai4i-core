import apiClient from "./api";
import { apiEndpoints } from "./apiEndpoints";
import {
  skillCreateResponseSchema,
  skillDeleteResponseSchema,
  skillDetailResponseSchema,
  skillListResponseSchema,
  skillVersionDetailResponseSchema,
  skillVersionResponseSchema,
  type SkillDetail,
  type SkillItem,
  type SkillListItem,
  type SkillVersionItem,
  type OwnerFilter,
} from "./dto/schemas/agentic";
import { fetchAllPages, PAGE_LIMIT } from "./registryPaging";

export type {
  SkillDetail,
  SkillItem,
  SkillListItem,
  SkillStatus,
  SkillVersionItem,
  SkillVersionSummary,
} from "./dto/schemas/agentic";

const ep = apiEndpoints.agentRegistry;

export const skillsKeys = {
  all: ["skills"] as const,
  list: (owner: OwnerFilter, tenantId?: number) => ["skills", "list", owner, tenantId ?? null] as const,
  detail: (id: string) => ["skills", id] as const,
  version: (id: string, version: number) => ["skills", id, "version", version] as const,
};

/** The .md file as a multipart `file` part, so the backend parses the front matter itself. */
function skillFileForm(file: File): FormData {
  const form = new FormData();
  form.append("file", file, file.name);
  return form;
}

// apiClient defaults to application/json, which makes axios serialize FormData as JSON.
const MULTIPART_CONFIG = { headers: { "Content-Type": "multipart/form-data" } };

/**
 * Skills the tenant can see (its own, global ones and other institutions'
 * public ones), without content. Retired ones are left out.
 */
export async function listSkills(owner: OwnerFilter, tenantId?: number): Promise<SkillListItem[]> {
  return fetchAllPages(async (cursor) => {
    const response = await apiClient.get(ep.skills, {
      params: { status: "active", owner, tenant_id: tenantId, limit: PAGE_LIMIT, cursor },
    });
    return skillListResponseSchema.parse(response.data).data;
  });
}

/** The skill with every version's metadata. Content comes from `getSkillVersion`. */
export async function getSkill(skillId: string): Promise<SkillDetail> {
  const response = await apiClient.get(ep.skill(skillId));
  return skillDetailResponseSchema.parse(response.data).data;
}

/** One version with its content. */
export async function getSkillVersion(skillId: string, version: number): Promise<SkillVersionItem> {
  const response = await apiClient.get(ep.skillVersion(skillId, version));
  return skillVersionDetailResponseSchema.parse(response.data).data;
}

/** Creates the skill and its version 1 as a draft. 409 if the name is taken. */
export async function createSkill(file: File): Promise<{ skill: SkillItem; version: SkillVersionItem }> {
  const response = await apiClient.post(ep.skills, skillFileForm(file), MULTIPART_CONFIG);
  return skillCreateResponseSchema.parse(response.data).data;
}

/** Adds a new draft version. The name must match the skill's. */
export async function addSkillVersion(skillId: string, file: File): Promise<SkillVersionItem> {
  const response = await apiClient.put(ep.skill(skillId), skillFileForm(file), MULTIPART_CONFIG);
  return skillVersionResponseSchema.parse(response.data).data;
}

/** draft → published. The version is frozen afterwards. */
export async function publishSkillVersion(skillId: string, version: number): Promise<SkillVersionItem> {
  const response = await apiClient.post(ep.skillVersionStep(skillId, version, "publish"));
  return skillVersionResponseSchema.parse(response.data).data;
}

/** published → deprecated. Agent versions already bound to it keep it. */
export async function deprecateSkillVersion(skillId: string, version: number): Promise<SkillVersionItem> {
  const response = await apiClient.post(ep.skillVersionStep(skillId, version, "deprecate"));
  return skillVersionResponseSchema.parse(response.data).data;
}

/** Retires the skill. 409 while a published or deprecated agent version uses it, unless an admin forces it. */
export async function deleteSkill(skillId: string, force = false): Promise<SkillItem> {
  const response = await apiClient.delete(ep.skill(skillId), { params: force ? { force: true } : undefined });
  return skillDeleteResponseSchema.parse(response.data).data;
}
