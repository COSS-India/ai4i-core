/**
 * Registry set-up through the API for the UI suites: a tool is published by
 * the review (output schema, a passing test, approve), an agent version by a
 * passing test of its tools and an approving review.
 */
import { expect } from "@playwright/test";

export type Api = (token: string, method: string, p: string, body?: unknown) => Promise<{ status: number; data: any }>;

const ANY_OBJECT = { type: "object" };
/** Test-server tools that don't return an object. */
const OUTPUT_SCHEMAS: Record<string, unknown> = { list_tiers: { type: "array" } };

/** Each required property with its first enum value or an empty value of its type. */
export function exampleArgs(schema: any): Record<string, unknown> {
  const props = schema?.properties ?? {};
  const out: Record<string, unknown> = {};
  for (const name of schema?.required ?? []) {
    const p = props[name] ?? {};
    out[name] = p.enum?.length ? p.enum[0] : ({ integer: 1, number: 1, boolean: false, object: {}, array: [] } as any)[p.type] ?? "e2e";
  }
  return out;
}

/** Publishes the tool's newest version; returns the tool detail. */
export async function publishTool(api: Api, token: string, toolId: string, args?: Record<string, unknown>) {
  const tool = (await api(token, "GET", `/tools/${toolId}`)).data;
  const version = tool.versions[0];
  const path = `/tools/${toolId}/versions/${version.version}`;
  if (!version.output_schema) {
    const r = await api(token, "PATCH", path, { output_schema: OUTPUT_SCHEMAS[tool.name] ?? ANY_OBJECT });
    expect(r.status, JSON.stringify(r.data)).toBe(200);
  }
  const t = await api(token, "POST", `${path}/tests`, { arguments: args ?? exampleArgs(version.input_schema) });
  expect(t.status, JSON.stringify(t.data)).toBe(201);
  expect(t.data.passed, JSON.stringify(t.data)).toBe(true);
  const r = await api(token, "POST", `${path}/review`, { decision: "approve" });
  expect(r.status, JSON.stringify(r.data)).toBe(200);
  return r.data;
}

export async function approveAgentVersion(api: Api, token: string, agentId: string, version = 1) {
  const t = await api(token, "POST", `/agents/${agentId}/versions/${version}/tests`, { arguments: {} });
  expect(t.status, JSON.stringify(t.data)).toBe(201);
  expect(t.data.passed, JSON.stringify(t.data)).toBe(true);
  const r = await api(token, "POST", `/agents/${agentId}/versions/${version}/review`, { decision: "approve" });
  expect(r.status, JSON.stringify(r.data)).toBe(200);
  return r.data;
}
