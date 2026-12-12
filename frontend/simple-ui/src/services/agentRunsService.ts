import apiClient, { getApiBaseUrl, getJwtToken } from "./api";
import { apiEndpoints } from "./apiEndpoints";
import {
  runCreatedSchema,
  runListSchema,
  runResponseSchema,
  type RunCreated,
  type RunList,
  type RunResponse,
} from "./dto/schemas/agentic";
import { readSseStream, type SseMessage } from "../utils/sseParser";

export type { RunCreated, RunList, RunResponse, RunSummary, RunTotals } from "./dto/schemas/agentic";

const ep = apiEndpoints.agentRuntime;

export interface CreateRunBody {
  agent_id: string;
  version?: number;
  thread_id?: string;
  input: { messages: { role: "user" | "assistant"; content: string }[] };
}

/** POST /runs → 202 `{ run_id, thread_id, status }`; the run executes on a worker. */
export async function createRun(body: CreateRunBody): Promise<RunCreated> {
  const response = await apiClient.post(ep.runs, body);
  return runCreatedSchema.parse(response.data);
}

export const RUN_STATUSES = ["queued", "running", "completed", "failed", "cancelled", "expired"] as const;
export type RunStatus = (typeof RUN_STATUSES)[number];

export interface ListRunsParams {
  agent_id?: string;
  thread_id?: string;
  status?: RunStatus;
  /** 1–100; the API defaults to 20. */
  limit?: number;
  /** `next_cursor` of the previous page. */
  cursor?: string;
}

/** GET /runs: the tenant's runs, newest first, without input or output text. */
export async function listRuns(params: ListRunsParams): Promise<RunList> {
  const response = await apiClient.get(ep.runs, { params });
  return runListSchema.parse(response.data);
}

export async function getRun(runId: string): Promise<RunResponse> {
  const response = await apiClient.get(ep.run(runId));
  return runResponseSchema.parse(response.data);
}

/** Takes effect at the run's next step boundary. */
export async function cancelRun(runId: string): Promise<RunCreated> {
  const response = await apiClient.post(ep.runCancel(runId));
  return runCreatedSchema.parse(response.data);
}

/** Non-2xx answer from the events stream, with the API's `{detail}` parsed. */
export class RunStreamHttpError extends Error {
  readonly status: number;
  readonly code: string | null;

  constructor(status: number, code: string | null, message: string) {
    super(message);
    this.name = "RunStreamHttpError";
    this.status = status;
    this.code = code;
  }
}

async function httpError(response: Response): Promise<RunStreamHttpError> {
  let code: string | null = null;
  let message = `Event stream failed (${response.status})`;
  try {
    const body = (await response.json()) as { detail?: unknown };
    const detail = body.detail;
    if (typeof detail === "string") message = detail;
    else if (detail && typeof detail === "object") {
      const d = detail as { code?: unknown; message?: unknown };
      if (typeof d.code === "string") code = d.code;
      if (typeof d.message === "string") message = d.message;
    }
  } catch {
    // Body was not JSON; keep the status message.
  }
  return new RunStreamHttpError(response.status, code, message);
}

async function openEventStream(
  runId: string,
  lastEventId: string | null,
  signal: AbortSignal,
): Promise<Response> {
  const { default: authService } = await import("./authService");
  await authService.refreshIfExpiringSoon(5);

  const request = (token: string | null) => {
    const headers: Record<string, string> = { Accept: "text/event-stream" };
    if (token) headers.Authorization = `Bearer ${token}`;
    if (lastEventId) headers["Last-Event-ID"] = lastEventId;
    return fetch(`${getApiBaseUrl()}${ep.runEvents(runId)}`, {
      method: "GET",
      headers,
      signal,
      cache: "no-store",
    });
  };

  let response = await request(getJwtToken());
  if (response.status === 401 && authService.getRefreshToken()) {
    const refreshed = await authService.refreshToken();
    response = await request(refreshed.access_token);
  }
  return response;
}

/**
 * Reads GET /runs/{id}/events once, from `lastEventId` on. Resolves when the
 * server closes the stream (it does so after a terminal event); rejects on a
 * non-2xx answer or a dropped connection. The caller reconnects with the last
 * `id` it saw to resume without gaps.
 */
export async function readRunEvents(
  runId: string,
  lastEventId: string | null,
  onMessage: (message: SseMessage) => void,
  signal: AbortSignal,
): Promise<void> {
  const response = await openEventStream(runId, lastEventId, signal);
  if (!response.ok) throw await httpError(response);
  if (!response.body) throw new Error("Event stream has no body");
  await readSseStream(response.body, onMessage, signal);
}
