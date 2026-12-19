/// <reference types="jest" />

import { bindableToolVersions, bodyFromForm, emptyAgentForm } from "../../src/components/agents/agentForm";
import type { BindableToolVersion } from "../../src/services/agentRegistryService";

const version = (id: string, status: string, toolStatus: string) =>
  ({ id, status, tool_status: toolStatus }) as BindableToolVersion;

describe("bindableToolVersions", () => {
  it("offers only published versions of active tools", () => {
    const catalog = [
      version("ok", "published", "active"),
      version("blocked-tool", "published", "blocked"),
      version("retired-tool", "published", "retired"),
      version("draft", "draft", "active"),
      version("deprecated", "deprecated", "active"),
    ];
    expect(bindableToolVersions(catalog).map((v) => v.id)).toEqual(["ok"]);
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
