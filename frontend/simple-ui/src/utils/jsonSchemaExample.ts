/**
 * A starting value for a JSON Schema: required properties filled with a
 * placeholder of their type, so a reviewer edits arguments instead of
 * typing them from scratch. Not a validator; the gateway checks the input.
 */
import { utf8ByteLength } from "./helpers";

type Schema = Record<string, unknown>;

function isSchema(value: unknown): value is Schema {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

export function exampleFromSchema(schema: unknown, depth = 0): unknown {
  if (!isSchema(schema) || depth > 4) return null;
  if ("default" in schema) return schema.default;
  if (Array.isArray(schema.examples) && schema.examples.length) return schema.examples[0];
  if (Array.isArray(schema.enum) && schema.enum.length) return schema.enum[0];
  const type = Array.isArray(schema.type) ? schema.type[0] : schema.type;
  switch (type) {
    case "object": {
      const properties = isSchema(schema.properties) ? schema.properties : {};
      const required = Array.isArray(schema.required) ? (schema.required as string[]) : [];
      return Object.fromEntries(required.map((key) => [key, exampleFromSchema(properties[key], depth + 1)]));
    }
    case "array":
      return [];
    case "integer":
    case "number":
      return 0;
    case "boolean":
      return false;
    case "string":
      return "";
    default:
      return null;
  }
}

/** Size of ``value`` as compact JSON, the way the registry measures documents and arguments. */
export function jsonByteSize(value: unknown): number {
  return utf8ByteLength(JSON.stringify(value));
}

/** Parses an editor's JSON text; `error` says why it can't be used. */
export function parseJsonObject(text: string): { value: Record<string, unknown> | null; error: string | null } {
  if (!text.trim()) return { value: {}, error: null };
  try {
    const value: unknown = JSON.parse(text);
    if (!isSchema(value)) return { value: null, error: "Enter a JSON object." };
    return { value, error: null };
  } catch {
    return { value: null, error: "Not valid JSON." };
  }
}
