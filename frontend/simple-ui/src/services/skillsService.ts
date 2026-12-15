/**
 * Skills API.
 *
 * FRONTEND ONLY FOR NOW: there is no skills backend yet, so skills are kept in
 * this browser tab's sessionStorage and are gone when the tab closes. The
 * functions are async and shaped like the planned REST calls so that, once the
 * backend exists, only their bodies change (add the paths to apiEndpoints.ts
 * and call apiService with a responseSchema); callers stay as they are.
 */

import type { Skill, SkillCreate } from "../types/skills";
import { utf8ByteLength } from "../utils/skillMarkdown";

export type { Skill, SkillCreate } from "../types/skills";

export const skillsKeys = {
  all: ["skills"] as const,
};

const STORAGE_KEY = "ai4i.skills.local";

function readStore(): Skill[] {
  if (typeof window === "undefined") return [];
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? (parsed as Skill[]) : [];
  } catch {
    return [];
  }
}

function writeStore(skills: Skill[]): void {
  window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(skills));
}

function newId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

/** Planned: GET /skills. Newest first. */
export async function listSkills(): Promise<Skill[]> {
  return readStore().sort((a, b) => b.created_at.localeCompare(a.created_at));
}

/** Planned: POST /skills. Rejects a name already in use (the backend's 409). */
export async function createSkill(body: SkillCreate): Promise<Skill> {
  const skills = readStore();
  const taken = skills.some((s) => s.name.toLowerCase() === body.name.toLowerCase());
  if (taken) {
    throw new Error(`A skill named "${body.name}" already exists. Change the name in the file and upload it again.`);
  }
  const skill: Skill = {
    id: newId(),
    ...body,
    size_bytes: utf8ByteLength(body.content),
    created_at: new Date().toISOString(),
  };
  writeStore([...skills, skill]);
  return skill;
}

/** Planned: DELETE /skills/{id}. */
export async function deleteSkill(id: string): Promise<void> {
  writeStore(readStore().filter((s) => s.id !== id));
}
