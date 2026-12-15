import {
  checkSkillFile,
  parseSkillMarkdown,
  SAMPLE_SKILL_MD,
  SKILL_MAX_BYTES,
} from "../../src/utils/skillMarkdown";

const skillFile = (frontMatter: string, body = "# Steps\n\nDo the thing.") =>
  `---\n${frontMatter}\n---\n\n${body}\n`;

describe("parseSkillMarkdown", () => {
  it("accepts the downloadable sample", () => {
    const result = parseSkillMarkdown(SAMPLE_SKILL_MD);
    expect(result.ok).toBe(true);
    if (result.ok) expect(result.skill.name).toBe("llm-prompt-review");
  });

  it("reads name, description and the body after the front matter", () => {
    const result = parseSkillMarkdown(skillFile('name: my_skill\ndescription: "Does a thing."'));
    expect(result).toEqual({
      ok: true,
      skill: { name: "my_skill", description: "Does a thing.", body: "# Steps\n\nDo the thing." },
    });
  });

  it("handles Windows line endings and a byte order mark", () => {
    const text = "﻿" + skillFile("name: a\ndescription: b").replace(/\n/g, "\r\n");
    expect(parseSkillMarkdown(text).ok).toBe(true);
  });

  it("rejects a file without front matter", () => {
    const result = parseSkillMarkdown("# Just markdown");
    expect(result.ok).toBe(false);
  });

  it("lists every problem at once", () => {
    const result = parseSkillMarkdown(skillFile("name: has space", ""));
    expect(result.ok).toBe(false);
    if (!result.ok) {
      expect(result.errors).toHaveLength(3); // bad name, no description, no body
    }
  });

  it("rejects a description over the limit", () => {
    const result = parseSkillMarkdown(skillFile(`name: a\ndescription: ${"x".repeat(1025)}`));
    expect(result.ok).toBe(false);
  });
});

describe("checkSkillFile", () => {
  const file = (name: string, size: number) => new File(["x".repeat(size)], name);

  it("accepts a .md file within the size limit", () => {
    expect(checkSkillFile(file("Skill.MD", 10))).toBeNull();
  });

  it("rejects other extensions, empty files and oversize files", () => {
    expect(checkSkillFile(file("skill.txt", 10))).not.toBeNull();
    expect(checkSkillFile(file("skill.md", 0))).not.toBeNull();
    expect(checkSkillFile(file("skill.md", SKILL_MAX_BYTES + 1))).not.toBeNull();
  });
});
