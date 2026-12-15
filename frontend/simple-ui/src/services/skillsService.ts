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
  // randomUUID exists only in secure contexts (HTTPS or localhost);
  // getRandomValues also works over plain HTTP.
  if (typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

/**
 * Runs fn and returns its result as a promise, so these stand-ins keep the
 * shape of the planned REST calls. A throw becomes a rejection, the same as
 * it would in an async function.
 */
function asPromise<T>(fn: () => T): Promise<T> {
  try {
    return Promise.resolve(fn());
  } catch (error) {
    return Promise.reject(error instanceof Error ? error : new Error(String(error)));
  }
}

/** Planned: GET /skills. Newest first. */
export function listSkills(): Promise<Skill[]> {
  return asPromise(() => readStore().sort((a, b) => b.created_at.localeCompare(a.created_at)));
}

/** Planned: POST /skills. Rejects a name already in use (the backend's 409). */
export function createSkill(body: SkillCreate): Promise<Skill> {
  return asPromise(() => {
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
  });
}

/** Planned: DELETE /skills/{id}. */
export function deleteSkill(id: string): Promise<void> {
  return asPromise(() => writeStore(readStore().filter((s) => s.id !== id)));
}
