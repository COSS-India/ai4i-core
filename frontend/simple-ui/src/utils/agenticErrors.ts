import { isAxiosError, type AxiosError } from "axios";

/**
 * Error body of the agent registry (platform-core) and agent runtime:
 * - `{ detail: { code, message, details?: { errors: [{ code, message, field? }] } } }`
 *   (app errors; agent publish lists one entry per failure)
 * - `{ detail: [{ loc, msg }] }` (request validation, 422)
 * - `{ detail: "..." }` (gateway)
 */
export interface AgenticErrorItem {
  code: string | null;
  message: string;
  /** Where the failure is: `model_service_id`, `spec.<path>`, `bindings.<exposed_name>`, a request field. */
  field: string | null;
}

export interface AgenticApiError {
  status: number | null;
  code: string | null;
  message: string;
  /** Every failure the API listed (publish validation, request validation). */
  details: AgenticErrorItem[];
}

type ValidationItem = { loc?: unknown; msg?: unknown };

function validationItem(item: ValidationItem): AgenticErrorItem {
  const loc = Array.isArray(item.loc) ? item.loc.filter((p) => p !== "body").join(".") : "";
  return {
    code: null,
    message: typeof item.msg === "string" ? item.msg : "Invalid value",
    field: loc || null,
  };
}

function errorItem(value: unknown): AgenticErrorItem | null {
  if (!value || typeof value !== "object") return null;
  const e = value as { code?: unknown; message?: unknown; field?: unknown };
  if (typeof e.message !== "string") return null;
  return {
    code: typeof e.code === "string" ? e.code : null,
    message: e.message,
    field: typeof e.field === "string" ? e.field : null,
  };
}

function itemMessage(item: AgenticErrorItem): string {
  return item.field ? `${item.field}: ${item.message}` : item.message;
}

/** `{ detail: [{ loc, msg }] }`: request validation (422). */
function fromValidationList(detail: unknown[], status: number | null, fallback: string): AgenticApiError {
  const details = detail.map((d) => validationItem(d as ValidationItem));
  const first = details[0];
  return { status, code: "VALIDATION_ERROR", message: first ? itemMessage(first) : fallback, details };
}

/** `{ detail: { code, message, details?: { errors } } }`: app errors. */
function fromAppError(detail: object, status: number | null, fallback: string): AgenticApiError {
  const d = detail as { code?: unknown; message?: unknown; details?: { errors?: unknown } };
  const errors = Array.isArray(d.details?.errors)
    ? d.details.errors.map(errorItem).filter((e): e is AgenticErrorItem => e !== null)
    : [];
  return {
    status,
    code: typeof d.code === "string" ? d.code : null,
    message: typeof d.message === "string" ? d.message : fallback,
    details: errors,
  };
}

function fromAxiosError(error: AxiosError, fallback: string): AgenticApiError {
  const status = error.response?.status ?? null;
  const detail = (error.response?.data as { detail?: unknown } | undefined)?.detail;
  if (Array.isArray(detail)) return fromValidationList(detail, status, fallback);
  if (detail && typeof detail === "object") return fromAppError(detail, status, fallback);
  if (typeof detail === "string") return { status, code: null, message: detail, details: [] };
  if (!error.response) {
    return { status: null, code: null, message: "Network error - please check your connection", details: [] };
  }
  return { status, code: null, message: fallback, details: [] };
}

export function parseAgenticError(error: unknown, fallback: string): AgenticApiError {
  if (isAxiosError(error)) return fromAxiosError(error, fallback);
  if (error instanceof Error && error.message) {
    const status = (error as Error & { status?: number }).status ?? null;
    return { status, code: null, message: error.message, details: [] };
  }
  return { status: null, code: null, message: fallback, details: [] };
}
