/// <reference types="jest" />

import { bindableTools, bodyFromForm, emptyAgentForm } from "../../src/components/agents/agentForm";
import type { ToolCatalogItem } from "../../src/services/agentRegistryService";

const entry = (id: string, published: number | null, serverStatus: string, removedAt: string | null = null) =>
  ({ id, published_version: published, removed_at: removedAt, tool_server: { status: serverStatus } }) as unknown as ToolCatalogItem;

describe("bindableTools", () => {
  it("offers tools with a published version, on an active server, still listed by it", () => {
    const catalog = [
      entry("ok", 1, "active"),
      entry("unpublished", null, "active"),
      entry("suspended-server", 1, "suspended"),
      entry("removed", 1, "active", "2026-12-01T00:00:00Z"),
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
