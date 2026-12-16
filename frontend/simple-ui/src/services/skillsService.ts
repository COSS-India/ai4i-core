import apiClient from "./api";
import { apiEndpoints } from "./apiEndpoints";
import {
  skillCreateResponseSchema,
  skillDeleteResponseSchema,
  skillDetailResponseSchema,
  skillListResponseSchema,
  skillVersionResponseSchema,
  type SkillDetail,
  type SkillItem,
  type SkillListItem,
  type SkillVersionItem,
} from "./dto/schemas/agentic";

export type {
  SkillDetail,
  SkillItem,
  SkillListItem,
  SkillStatus,
  SkillVersionItem,
} from "./dto/schemas/agentic";

const ep = apiEndpoints.agentRegistry;

export const skillsKeys = {
  all: ["skills"] as const,
  detail: (id: string) => ["skills", id] as const,
};

/** What an upload sends: the parsed file. `content` is the instructions, without front matter. */
export interface SkillUploadBody {
  name: string;
  description: string;
  content: string;
}

/** Skills the tenant can see (its own and global), without content. Retired ones are left out. */
export async function listSkills(): Promise<SkillListItem[]> {
  const response = await apiClient.get(ep.skills, { params: { status: "active" } });
  return skillListResponseSchema.parse(response.data).data.items;
}

/** The skill with every version, content included. */
export async function getSkill(skillId: string): Promise<SkillDetail> {
  const response = await apiClient.get(ep.skill(skillId));
  return skillDetailResponseSchema.parse(response.data).data;
}

/** Creates the skill and its version 1 as a draft. 409 if the name is taken. */
export async function createSkill(body: SkillUploadBody): Promise<{ skill: SkillItem; version: SkillVersionItem }> {
  const response = await apiClient.post(ep.skills, body);
  return skillCreateResponseSchema.parse(response.data).data;
}

/** Adds a new draft version. The name must match the skill's. */
export async function addSkillVersion(skillId: string, body: SkillUploadBody): Promise<SkillVersionItem> {
  const response = await apiClient.put(ep.skill(skillId), body);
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
