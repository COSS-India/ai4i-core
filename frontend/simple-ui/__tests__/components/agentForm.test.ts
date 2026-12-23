/// <reference types="jest" />

import {
  bindableTools,
  bodyFromForm,
  emptyAgentForm,
  validateAgentForm,
  type AgentRegistryLimits,
} from "../../src/components/agents/agentForm";
import type { ToolCatalogItem } from "../../src/services/agentRegistryService";

const entry = (id: string, status: string, serverStatus: string, removedAt: string | null = null) =>
  ({ id, status, removed_at: removedAt, tool_server: { status: serverStatus } }) as unknown as ToolCatalogItem;

describe("bindableTools", () => {
  it("offers published tools on an active server that still lists them", () => {
    const catalog = [
      entry("ok", "published", "active"),
      entry("unpublished", "draft", "active"),
      entry("disabled", "disabled", "active"),
      entry("suspended-server", "published", "suspended"),
      entry("removed", "published", "active", "2026-12-01T00:00:00Z"),
    ];
    expect(bindableTools(catalog).map((e) => e.id)).toEqual(["ok"]);
  });
});

describe("bodyFromForm skills", () => {
  it("sends the picked skills, with a version only when one is pinned", () => {
    const form = {
      ...emptyAgentForm(),
      skills: [
        { key: "a", skillId: "skill-1" },
        { key: "b", skillId: "skill-2", version: 3 },
      ],
    };
    expect(bodyFromForm(form).skills).toEqual([{ skill_id: "skill-1" }, { skill_id: "skill-2", version: 3 }]);
  });
});

/** What GET /agents/limits returns for agents in these tests. */
const range = (min: number, max: number, def: number) => ({ min, max, default: def });
const LIMITS: AgentRegistryLimits = {
  instructions_max_bytes: 100,
  temperature: { min: 0, max: 2 },
  spec_limits: {
    max_steps: range(1, 50, 20),
    max_tool_calls: range(0, 100, 30),
    max_input_tokens: range(1, 1_000_000, 200_000),
    max_output_tokens: range(1, 1_000_000, 20_000),
    max_wall_clock_s: range(1, 600, 300),
    max_same_call_repeats: range(0, 100, 2),
  },
  max_tools: 32,
  max_skills: 20,
};

describe("platform limits come from the API", () => {
  it("starts a new agent at the platform's defaults", () => {
    expect(emptyAgentForm(LIMITS).limits).toEqual({
      max_steps: "20",
      max_tool_calls: "30",
      max_input_tokens: "200000",
      max_output_tokens: "20000",
      max_wall_clock_s: "300",
      max_same_call_repeats: "2",
    });
  });

  it("checks limits and instructions against the platform's values", () => {
    const form = {
      ...emptyAgentForm(LIMITS),
      name: "a",
      modelServiceId: "svc",
      instructions: "x".repeat(101),
      limits: { ...emptyAgentForm(LIMITS).limits, max_steps: "51", max_tool_calls: "-1" },
    };
    const errors = validateAgentForm(form, { requireName: true, limits: LIMITS });
    expect(errors["limits.max_steps"]).toBe("Platform maximum is 50.");
    expect(errors["limits.max_tool_calls"]).toBe("Enter a whole number.");
    expect(errors.instructions).toBeDefined();
  });
});
