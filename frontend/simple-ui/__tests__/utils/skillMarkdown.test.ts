import { checkSkillFile, parseSkillMarkdown, SAMPLE_SKILL_MD, type SkillLimits } from "../../src/utils/skillMarkdown";

/** What GET /agents/limits returns for skills in these tests. */
const LIMITS: SkillLimits = { file_max_bytes: 80 * 1024, content_max_bytes: 20 * 1024, description_max_chars: 1024 };

const skillFile = (frontMatter: string, body = "# Steps\n\nDo the thing.") =>
  `---\n${frontMatter}\n---\n\n${body}\n`;

describe("parseSkillMarkdown", () => {
  it("accepts the downloadable sample", () => {
    const result = parseSkillMarkdown(SAMPLE_SKILL_MD, LIMITS);
    expect(result.ok).toBe(true);
    if (result.ok) expect(result.skill.name).toBe("model-selection-guide");
  });

  it("reads name, description and the body after the front matter", () => {
    const result = parseSkillMarkdown(skillFile('name: my-skill\ndescription: "Does a thing."'), LIMITS);
    expect(result).toEqual({
      ok: true,
      skill: { name: "my-skill", description: "Does a thing.", body: "# Steps\n\nDo the thing." },
    });
  });

  it("handles Windows line endings and a byte order mark", () => {
    const text = "﻿" + skillFile("name: a\ndescription: b").replace(/\n/g, "\r\n");
    expect(parseSkillMarkdown(text, LIMITS).ok).toBe(true);
  });

  it("rejects a file without front matter", () => {
    const result = parseSkillMarkdown("# Just markdown", LIMITS);
    expect(result.ok).toBe(false);
  });

  it("lists every problem at once", () => {
    const result = parseSkillMarkdown(skillFile("name: has space", ""), LIMITS);
    expect(result.ok).toBe(false);
    if (!result.ok) {
      expect(result.errors).toHaveLength(3); // bad name, no description, no body
    }
  });

  it("accepts only lowercase letters, digits and hyphens in the name", () => {
    expect(parseSkillMarkdown(skillFile("name: my_skill\ndescription: d"), LIMITS).ok).toBe(false);
    expect(parseSkillMarkdown(skillFile("name: MySkill\ndescription: d"), LIMITS).ok).toBe(false);
    expect(parseSkillMarkdown(skillFile("name: skill-2\ndescription: d"), LIMITS).ok).toBe(true);
  });

  it("rejects instructions over the limit", () => {
    const body = "x".repeat(LIMITS.content_max_bytes + 1);
    expect(parseSkillMarkdown(skillFile("name: a\ndescription: d", body), LIMITS).ok).toBe(false);
  });

  it("rejects a description over the limit", () => {
    const result = parseSkillMarkdown(skillFile(`name: a\ndescription: ${"x".repeat(LIMITS.description_max_chars + 1)}`), LIMITS);
    expect(result.ok).toBe(false);
  });
});

describe("checkSkillFile", () => {
  const file = (name: string, size: number) => new File(["x".repeat(size)], name);

  it("accepts a .md file within the size limit", () => {
    expect(checkSkillFile(file("Skill.MD", 10), LIMITS)).toBeNull();
  });

  it("rejects other extensions, empty files and oversize files", () => {
    expect(checkSkillFile(file("skill.txt", 10), LIMITS)).not.toBeNull();
    expect(checkSkillFile(file("skill.md", 0), LIMITS)).not.toBeNull();
    expect(checkSkillFile(file("skill.md", LIMITS.file_max_bytes + 1), LIMITS)).not.toBeNull();
  });
});
