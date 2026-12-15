/**
 * Reading and checking an uploaded skill file (.md).
 *
 * A skill file starts with a front matter block holding its name and
 * description, then the instructions in Markdown:
 *
 *   ---
 *   name: invoice-summary
 *   description: Summarise an invoice into line items, totals and due date.
 *   ---
 *   # Instructions
 *   ...
 */

export const SKILL_FILE_EXTENSION = ".md";
export const SKILL_MAX_BYTES = 32 * 1024;
export const SKILL_NAME_PATTERN = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/;
export const SKILL_DESCRIPTION_MAX_CHARS = 1024;

export interface ParsedSkill {
  name: string;
  description: string;
  /** The instructions after the front matter. */
  body: string;
}

export type SkillParseResult =
  | { ok: true; skill: ParsedSkill }
  | { ok: false; errors: string[] };

const FRONT_MATTER = /^---[ \t]*\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)/;

function unquote(value: string): string {
  const v = value.trim();
  const quoted =
    v.length >= 2 && ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'")));
  return quoted ? v.slice(1, -1) : v;
}

/** `key: value` lines of the front matter. Keys are lower-cased; later keys win. */
function readFrontMatter(block: string): Record<string, string> {
  const fields: Record<string, string> = {};
  for (const line of block.split(/\r?\n/)) {
    const match = /^([A-Za-z][\w-]*)[ \t]*:(.*)$/.exec(line);
    if (match) fields[match[1].toLowerCase()] = unquote(match[2]);
  }
  return fields;
}

export function utf8ByteLength(text: string): number {
  return new TextEncoder().encode(text).length;
}

/** File-level checks that need no reading: extension and size. */
export function checkSkillFile(file: File): string | null {
  if (!file.name.toLowerCase().endsWith(SKILL_FILE_EXTENSION)) {
    return "Please upload a Markdown (.md) file.";
  }
  if (file.size === 0) return "The file is empty.";
  if (file.size > SKILL_MAX_BYTES) {
    return `The file is larger than ${SKILL_MAX_BYTES / 1024} KB.`;
  }
  return null;
}

/** Parses the text of a skill file and lists every problem found. */
export function parseSkillMarkdown(content: string): SkillParseResult {
  const text = content.replace(/^﻿/, "");
  const match = FRONT_MATTER.exec(text);
  if (!match) {
    return {
      ok: false,
      errors: [
        "The file must start with a front matter block (between two --- lines) holding name and description. Download the sample to see the format.",
      ],
    };
  }

  const fields = readFrontMatter(match[1]);
  const name = fields.name ?? "";
  const description = fields.description ?? "";
  const body = text.slice(match[0].length).trim();

  const errors: string[] = [];
  if (!name) {
    errors.push("name is missing from the front matter.");
  } else if (!SKILL_NAME_PATTERN.test(name)) {
    errors.push(
      "name must be 1–64 characters: letters, numbers, hyphens (-) and underscores (_), starting with a letter or number.",
    );
  }
  if (!description) {
    errors.push("description is missing from the front matter.");
  } else if (description.length > SKILL_DESCRIPTION_MAX_CHARS) {
    errors.push(`description must be at most ${SKILL_DESCRIPTION_MAX_CHARS} characters.`);
  }
  if (!body) errors.push("The file has no instructions after the front matter.");

  return errors.length ? { ok: false, errors } : { ok: true, skill: { name, description, body } };
}

export const SAMPLE_SKILL_FILE_NAME = "sample-skill.md";

export const SAMPLE_SKILL_MD = `---
name: llm-prompt-review
description: Review a prompt written for a large language model and suggest a clearer, more reliable version. Use when the user shares a prompt or system instructions and asks how to improve them.
---

# LLM prompt review

## When to use

Use this skill when the user shares a prompt, system instructions or few-shot examples for an LLM and wants them improved, or asks why the model's answers are inconsistent.

## Steps

1. Work out the goal: what the model should produce, for whom, and in what format.
2. Check the prompt for common problems:
   - **Ambiguity:** instructions that can be read more than one way.
   - **Missing context:** facts, audience or constraints the model would have to guess.
   - **Conflicts:** instructions that contradict each other.
   - **Output format:** no clear format, length or structure for the answer.
   - **Examples:** too few, too similar, or not matching the instructions.
   - **Safety:** requests for personal data, or room for the model to make up facts.
3. Rewrite the prompt to fix each problem, keeping the user's intent and wording where it already works.
4. Suggest two or three test inputs, including an edge case, to check the new prompt against.

## Output

Reply with:

- **Issues found:** a short list, most important first
- **Improved prompt:** the full rewritten prompt in a code block
- **Test inputs:** the inputs to try, and what a good answer should look like
`;

/** "812 B" or "4.2 KB". */
export function formatSkillSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  return `${(bytes / 1024).toFixed(1)} KB`;
}
