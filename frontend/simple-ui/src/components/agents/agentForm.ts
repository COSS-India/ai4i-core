import type {
  AgentLimits,
  AgentSpec,
  AgentVersionBody,
  AgentVersionItem,
  LimitRange,
  RegistryLimits,
  ToolCatalogItem,
  Visibility,
} from "../../services/agentRegistryService";
import { formatFileSize } from "../../utils/helpers";

/** The agent part of GET /agents/limits. */
export type AgentRegistryLimits = RegistryLimits["agent"];

/** Tools an agent can be given: with a published version, on an active server. */
export function bindableTools(catalog: ToolCatalogItem[]): ToolCatalogItem[] {
  return catalog.filter((e) => e.published_version !== null && e.tool_server.status === "active" && !e.removed_at);
}

/** Why a bound tool can't run now, or null when it can. */
export function bindingProblem(entry: ToolCatalogItem): string | null {
  if (entry.tool_server.status !== "active") {
    return `Its server ${entry.tool_server.name} is ${entry.tool_server.status}. The version can be saved, but the review publishes it only once the server is active again.`;
  }
  if (entry.removed_at) {
    return "Its server no longer lists this tool. The agent version can be saved, but it can't call the tool until the server lists it again.";
  }
  if (entry.published_version === null) {
    return `This tool has no published version yet (version ${entry.version} is ${entry.status.replace("_", " ")}). The agent version can be saved, but the review publishes it only once the tool is published.`;
  }
  return null;
}

export const AGENT_NAME_RE = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/;
export const EXPOSED_NAME_RE = /^[a-zA-Z0-9_-]{1,64}$/;
export type LimitKey = keyof AgentLimits;

/** The spec limits the form edits. Their minima, maxima and defaults come from GET /agents/limits. */
export const LIMIT_FIELDS: { key: LimitKey; label: string; hintKey: string }[] = [
  { key: "max_steps", label: "Max steps", hintKey: "maxSteps" },
  { key: "max_tool_calls", label: "Max tool calls", hintKey: "maxToolCalls" },
  { key: "max_input_tokens", label: "Max input tokens", hintKey: "maxInputTokens" },
  { key: "max_output_tokens", label: "Max output tokens", hintKey: "maxOutputTokens" },
  { key: "max_wall_clock_s", label: "Wall clock (s)", hintKey: "maxWallClock" },
  { key: "max_same_call_repeats", label: "Same-call repeats", hintKey: "maxRepeats" },
];

/** A limit's platform range, or undefined when the platform didn't send it. */
export function limitRange(limits: AgentRegistryLimits, key: LimitKey): LimitRange | undefined {
  return limits.spec_limits[key];
}

export interface BindingDraft {
  /** Client-side row key. */
  key: string;
  toolId: string;
  /** A pinned tool version; undefined follows the latest published version (publish pins it). */
  version?: number;
  exposedName: string;
}

/** A skill picked for the agent. It follows the skill's latest published version; publish pins it. */
export interface SkillDraft {
  /** Client-side row key. */
  key: string;
  skillId: string;
  /** Set when the version already pins one; carried over unchanged. */
  version?: number;
}

export interface AgentFormState {
  name: string;
  /** Chosen when the agent is created; the agent page changes it later. */
  visibility: Visibility;
  modelServiceId: string;
  instructions: string;
  temperature: string;
  maxTokens: string;
  parallelToolCalls: boolean;
  limits: Record<LimitKey, string>;
  bindings: BindingDraft[];
  skills: SkillDraft[];
  /** spec.output is not edited here; it is carried over unchanged. */
  output: AgentSpec["output"];
}

let bindingSeq = 0;
export function newBindingKey(): string {
  bindingSeq += 1;
  return `binding-${bindingSeq}`;
}

let skillSeq = 0;
export function newSkillKey(): string {
  skillSeq += 1;
  return `skill-${skillSeq}`;
}

/** Starting values for a new agent; the limits start at the platform's defaults (empty until they are known). */
export function emptyAgentForm(limits?: AgentRegistryLimits): AgentFormState {
  const limitDefault = (key: LimitKey) => {
    const range = limits ? limitRange(limits, key) : undefined;
    return range ? String(range.default) : "";
  };
  return {
    name: "",
    visibility: "public",
    modelServiceId: "",
    instructions: "",
    temperature: "0.2",
    maxTokens: "2048",
    parallelToolCalls: false,
    limits: Object.fromEntries(LIMIT_FIELDS.map((f) => [f.key, limitDefault(f.key)])) as Record<LimitKey, string>,
    bindings: [],
    skills: [],
    output: { json_schema: null },
  };
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function str(value: unknown): string {
  return typeof value === "number" || typeof value === "string" ? String(value) : "";
}

export function formFromVersion(version: AgentVersionItem): AgentFormState {
  const spec = record(version.spec);
  const llm = record(spec.llm);
  const limits = record(spec.limits);
  const output = record(spec.output);
  const jsonSchema = output.json_schema;
  return {
    name: "",
    visibility: "public",
    modelServiceId: version.model_service_id,
    instructions: typeof spec.instructions === "string" ? spec.instructions : "",
    temperature: str(llm.temperature),
    maxTokens: str(llm.max_tokens),
    parallelToolCalls: llm.parallel_tool_calls === true,
    limits: {
      max_steps: str(limits.max_steps),
      max_tool_calls: str(limits.max_tool_calls),
      max_input_tokens: str(limits.max_input_tokens),
      max_output_tokens: str(limits.max_output_tokens),
      max_wall_clock_s: str(limits.max_wall_clock_s),
      max_same_call_repeats: str(limits.max_same_call_repeats),
    },
    // Only the owner's versions are edited, and they always carry the ids.
    bindings: version.bindings.map((b) => ({
      key: newBindingKey(),
      toolId: b.tool_id ?? "",
      ...(b.pin_latest || b.version === null ? {} : { version: b.version }),
      exposedName: b.exposed_name,
    })),
    skills: version.skills.map((s) => ({
      key: newSkillKey(),
      skillId: s.skill_id ?? "",
      ...(s.pin_latest ? {} : { version: s.version }),
    })),
    output: {
      json_schema: jsonSchema && typeof jsonSchema === "object" ? (jsonSchema as Record<string, unknown>) : null,
    },
  };
}

export type AgentFormErrors = Partial<Record<string, string>>;

function intValue(raw: string): number | null {
  if (!/^\d+$/.test(raw.trim())) return null;
  return Number(raw.trim());
}

export function validateAgentForm(
  form: AgentFormState,
  options: { requireName: boolean; limits: AgentRegistryLimits },
): AgentFormErrors {
  const { limits } = options;
  const errors: AgentFormErrors = {};
  if (options.requireName && !AGENT_NAME_RE.test(form.name)) {
    errors.name = "Start with a letter or digit; letters, digits, - and _ only; up to 64 characters.";
  }
  if (!form.modelServiceId) errors.modelServiceId = "Select a model.";
  if (!form.instructions.trim()) errors.instructions = "Enter the instructions.";
  else if (new TextEncoder().encode(form.instructions).length > limits.instructions_max_bytes) {
    errors.instructions = `Instructions exceed ${formatFileSize(limits.instructions_max_bytes)}.`;
  }
  const temperature = Number(form.temperature);
  const { min: tMin, max: tMax } = limits.temperature;
  if (form.temperature.trim() === "" || Number.isNaN(temperature) || temperature < tMin || temperature > tMax) {
    errors.temperature = `Enter a value from ${tMin} to ${tMax}.`;
  }
  const maxTokens = intValue(form.maxTokens);
  if (maxTokens === null || maxTokens < 1) errors.maxTokens = "Enter a whole number above 0.";
  for (const field of LIMIT_FIELDS) {
    const value = intValue(form.limits[field.key]);
    const range = limitRange(limits, field.key);
    const minimum = range?.min ?? 0;
    if (value === null || value < minimum) {
      errors[`limits.${field.key}`] = minimum === 0 ? "Enter a whole number." : `Enter a whole number from ${minimum}.`;
    } else if (range && value > range.max) {
      errors[`limits.${field.key}`] = `Platform maximum is ${range.max.toLocaleString("en-US")}.`;
    }
  }
  const names = form.bindings.map((b) => b.exposedName);
  form.bindings.forEach((b) => {
    if (!b.toolId) errors[`binding.${b.key}.tool`] = "Select a tool.";
    if (!EXPOSED_NAME_RE.test(b.exposedName)) {
      errors[`binding.${b.key}.name`] = "Letters, digits, - and _ only; up to 64 characters.";
    } else if (names.filter((n) => n === b.exposedName).length > 1) {
      errors[`binding.${b.key}.name`] = "Each tool needs a unique name.";
    }
  });
  form.skills.forEach((s) => {
    if (!s.skillId) errors[`skill.${s.key}`] = "Select a skill.";
  });
  return errors;
}

export function bodyFromForm(form: AgentFormState): AgentVersionBody {
  const limits = Object.fromEntries(
    LIMIT_FIELDS.map((f) => [f.key, Number(form.limits[f.key])]),
  ) as unknown as AgentLimits;
  return {
    model_service_id: form.modelServiceId,
    spec: {
      instructions: form.instructions,
      graph: "react",
      llm: {
        temperature: Number(form.temperature),
        max_tokens: Number(form.maxTokens),
        parallel_tool_calls: form.parallelToolCalls,
      },
      limits,
      output: form.output,
    },
    bindings: form.bindings.map((b) => ({
      tool_id: b.toolId,
      ...(b.version === undefined ? {} : { version: b.version }),
      exposed_name: b.exposedName,
    })),
    skills: form.skills.map((s) => ({
      skill_id: s.skillId,
      ...(s.version === undefined ? {} : { version: s.version }),
    })),
  };
}
