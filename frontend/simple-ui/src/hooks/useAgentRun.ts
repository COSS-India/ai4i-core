import { useCallback, useEffect, useRef, useState } from "react";
import {
  cancelRun,
  createRun,
  getRun,
  readRunEvents,
  RunStreamHttpError,
  type RunResponse,
  type RunTotals,
} from "../services/agentRunsService";
import {
  llmStepEventSchema,
  messageDeltaEventSchema,
  runStartedEventSchema,
  runTerminalEventSchema,
  toolStepEventSchema,
} from "../services/dto/schemas/agentic";
import type { SseMessage } from "../utils/sseParser";
import { parseAgenticError, type AgenticApiError } from "../utils/agenticErrors";

export type TimelineItem =
  | { kind: "started"; seq: string | null; version: number }
  | {
      kind: "llm";
      seq: string | null;
      step: number;
      inputTokens: number;
      outputTokens: number;
      latencyMs: number;
      toolCalls: number;
    }
  | {
      kind: "tool";
      seq: string | null;
      toolCallId: string;
      name: string;
      status: string;
      errorCode: string | null;
      latencyMs: number | null;
    }
  | { kind: "message"; seq: string | null; content: string };

export type TurnStatus =
  | "starting"
  | "queued"
  | "running"
  | "completed"
  | "failed"
  | "cancelled"
  | "expired"
  | "error";

export interface RunError {
  code: string | null;
  message: string;
}

export interface Turn {
  id: number;
  userText: string;
  version: number | null;
  runId: string | null;
  status: TurnStatus;
  timeline: TimelineItem[];
  output: unknown;
  error: RunError | null;
  totals: RunTotals | null;
  /** Stream dropped; reconnecting with Last-Event-ID. */
  reconnecting: boolean;
  cancelRequested: boolean;
}

/** The status a terminal event implies when its payload carries no usable one. */
const TERMINAL_FALLBACK_STATUS: Record<string, TurnStatus> = {
  "run.completed": "completed",
  "run.cancelled": "cancelled",
  "run.failed": "failed",
};
const TERMINAL_EVENTS: ReadonlySet<string> = new Set(Object.keys(TERMINAL_FALLBACK_STATUS));
const MAX_RECONNECTS = 6;

const ACTIVE_STATUSES: ReadonlySet<TurnStatus> = new Set(["starting", "queued", "running"]);
export const isTurnActive = (turn: Turn | undefined): boolean => !!turn && ACTIVE_STATUSES.has(turn.status);

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener("abort", () => {
      clearTimeout(timer);
      resolve();
    });
  });
}

type Seq = SseMessage["id"];

function applyRunStarted(turn: Turn, data: unknown, seq: Seq): Turn {
  const parsed = runStartedEventSchema.safeParse(data);
  if (!parsed.success) return turn;
  return {
    ...turn,
    status: "running",
    timeline: [...turn.timeline, { kind: "started", seq, version: parsed.data.version }],
  };
}

function applyLlmStep(turn: Turn, data: unknown, seq: Seq): Turn {
  const parsed = llmStepEventSchema.safeParse(data);
  if (!parsed.success) return turn;
  const d = parsed.data;
  return {
    ...turn,
    status: "running",
    timeline: [
      ...turn.timeline,
      {
        kind: "llm",
        seq,
        // Ordinal among model calls; the event's `step` counts tool steps too.
        step: turn.timeline.filter((item) => item.kind === "llm").length + 1,
        inputTokens: d.input_tokens,
        outputTokens: d.output_tokens,
        latencyMs: d.latency_ms,
        toolCalls: d.tool_calls,
      },
    ],
  };
}

function applyToolStep(turn: Turn, data: unknown, seq: Seq, completed: boolean): Turn {
  const parsed = toolStepEventSchema.safeParse(data);
  if (!parsed.success) return turn;
  const d = parsed.data;
  const item: TimelineItem = {
    kind: "tool",
    seq,
    toolCallId: d.tool_call_id,
    name: d.exposed_name,
    status: d.status,
    errorCode: d.error_code ?? null,
    latencyMs: completed ? (d.latency_ms ?? null) : null,
  };
  // One row per tool call: completion replaces its "started" row.
  const index = turn.timeline.findIndex((t) => t.kind === "tool" && t.toolCallId === d.tool_call_id);
  const timeline =
    index === -1 ? [...turn.timeline, item] : turn.timeline.map((t, i) => (i === index ? item : t));
  return { ...turn, status: "running", timeline };
}

function applyMessageDelta(turn: Turn, data: unknown, seq: Seq): Turn {
  const parsed = messageDeltaEventSchema.safeParse(data);
  if (!parsed.success) return turn;
  return { ...turn, timeline: [...turn.timeline, { kind: "message", seq, content: parsed.data.content }] };
}

const TERMINAL_STATUSES: ReadonlySet<string> = new Set(["completed", "failed", "cancelled", "expired"]);

function applyRunTerminal(turn: Turn, data: unknown, event: string): Turn {
  const parsed = runTerminalEventSchema.safeParse(data);
  const d = parsed.success ? parsed.data : null;
  const status = (d?.status && TERMINAL_STATUSES.has(d.status) ? d.status : TERMINAL_FALLBACK_STATUS[event]) as TurnStatus;
  return {
    ...turn,
    status,
    output: d?.output ?? turn.output,
    totals: d?.totals ?? turn.totals,
    error: d?.error ? { code: d.error.code ?? null, message: d.error.message ?? "Run failed." } : turn.error,
  };
}

export function applyEvent(turn: Turn, message: SseMessage): Turn {
  let data: unknown;
  try {
    data = JSON.parse(message.data);
  } catch {
    return turn;
  }
  const seq = message.id;
  switch (message.event) {
    case "run.started":
      return applyRunStarted(turn, data, seq);
    case "step.llm.completed":
      return applyLlmStep(turn, data, seq);
    case "step.tool.started":
    case "step.tool.completed":
      return applyToolStep(turn, data, seq, message.event === "step.tool.completed");
    case "message.delta":
      return applyMessageDelta(turn, data, seq);
    case "run.completed":
    case "run.failed":
    case "run.cancelled":
      return applyRunTerminal(turn, data, message.event);
    default:
      return turn;
  }
}

/** A 4xx other than 429 will not succeed on retry, so the stream is not resumed. */
function isFatalStreamError(error: unknown): error is RunStreamHttpError {
  return error instanceof RunStreamHttpError && error.status >= 400 && error.status < 500 && error.status !== 429;
}

interface StreamState {
  lastEventId: string | null;
  terminal: boolean;
  /** Consecutive drops; reset by every event received. */
  failures: number;
}

/** Reads the event stream once. Returns the error if it is fatal, otherwise null. */
async function readOnce(
  runId: string,
  state: StreamState,
  onMessage: (message: SseMessage) => void,
  signal: AbortSignal,
): Promise<RunStreamHttpError | null> {
  try {
    await readRunEvents(runId, state.lastEventId, onMessage, signal);
  } catch (error) {
    if (!signal.aborted && isFatalStreamError(error)) return error;
  }
  return null;
}

/**
 * Follows the run's events, resuming with Last-Event-ID after a drop, until a
 * terminal event, an abort, a fatal error (returned) or too many drops.
 *
 * Each attempt depends on the previous one (its Last-Event-ID and backoff), so
 * it retries by calling itself after the wait rather than looping. The call
 * comes after an await, so the stack does not grow.
 */
async function streamWithRetries(
  runId: string,
  state: StreamState,
  onMessage: (message: SseMessage) => void,
  signal: AbortSignal,
  onReconnect: () => void,
): Promise<RunStreamHttpError | null> {
  if (state.terminal || signal.aborted) return null;
  const fatal = await readOnce(runId, state, onMessage, signal);
  if (fatal) return fatal;
  if (state.terminal || signal.aborted) return null;
  // Dropped, or closed without a terminal event: the run may have ended between reads.
  state.failures += 1;
  if (state.failures > MAX_RECONNECTS) return null;
  onReconnect();
  await wait(Math.min(1000 * 2 ** (state.failures - 1), 10_000), signal);
  return streamWithRetries(runId, state, onMessage, signal, onReconnect);
}

function finalStatus(turn: Turn, run: RunResponse, sawTerminalEvent: boolean): TurnStatus {
  if (TERMINAL_STATUSES.has(run.status)) return run.status as TurnStatus;
  return sawTerminalEvent ? turn.status : "error";
}

function finalError(turn: Turn, run: RunResponse, status: TurnStatus): RunError | null {
  if (run.error) return { code: run.error.code ?? null, message: run.error.message ?? "Run failed." };
  if (status === "error") return { code: null, message: "Lost the connection to the run's event stream." };
  return turn.error;
}

/** The turn's final state from the run itself (also covers a stream that could not be resumed). */
function applyRunResult(turn: Turn, run: RunResponse, sawTerminalEvent: boolean): Turn {
  const status = finalStatus(turn, run, sawTerminalEvent);
  return {
    ...turn,
    status,
    reconnecting: false,
    totals: run.totals,
    output: run.output ?? turn.output,
    error: finalError(turn, run, status),
  };
}

/** Loading the run failed: keep what the stream reported, or fail the turn if it never ended. */
function applyRunLoadFailure(turn: Turn, sawTerminalEvent: boolean, error: AgenticApiError): Turn {
  if (sawTerminalEvent) return { ...turn, reconnecting: false };
  return { ...turn, reconnecting: false, status: "error", error: { code: error.code, message: error.message } };
}

function statusAfterCreate(runStatus: string, current: TurnStatus): TurnStatus {
  if (runStatus === "running") return "running";
  return current === "starting" ? "queued" : current;
}

/**
 * Playground run loop: POST /runs, then follow GET /runs/{id}/events (fetch +
 * stream parser, reconnecting with Last-Event-ID), then GET /runs/{id} for the
 * final totals. Keeps thread_id so the next message continues the conversation.
 */
export function useAgentRun(agentId: string) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [threadId, setThreadId] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const turnSeq = useRef(0);

  const updateTurn = useCallback((id: number, change: (turn: Turn) => Turn) => {
    setTurns((prev) => prev.map((t) => (t.id === id ? change(t) : t)));
  }, []);

  useEffect(() => () => abortRef.current?.abort(), []);

  const follow = useCallback(
    async (turnId: number, runId: string, signal: AbortSignal) => {
      const state: StreamState = { lastEventId: null, terminal: false, failures: 0 };
      const onMessage = (message: SseMessage) => {
        if (message.id) state.lastEventId = message.id;
        state.failures = 0;
        if (TERMINAL_EVENTS.has(message.event)) state.terminal = true;
        updateTurn(turnId, (t) => ({ ...applyEvent(t, message), reconnecting: false }));
      };
      const onReconnect = () => updateTurn(turnId, (t) => ({ ...t, reconnecting: true }));

      const fatal = await streamWithRetries(runId, state, onMessage, signal, onReconnect);
      if (signal.aborted) return;
      if (fatal) {
        updateTurn(turnId, (t) => ({
          ...t,
          status: "error",
          reconnecting: false,
          error: { code: fatal.code, message: fatal.message },
        }));
        return;
      }

      try {
        const run = await getRun(runId);
        updateTurn(turnId, (t) => applyRunResult(t, run, state.terminal));
      } catch (error) {
        const parsed = parseAgenticError(error, "Could not load the run's totals.");
        updateTurn(turnId, (t) => applyRunLoadFailure(t, state.terminal, parsed));
      }
    },
    [updateTurn],
  );

  const send = useCallback(
    async (text: string, version: number | null) => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      turnSeq.current += 1;
      const turnId = turnSeq.current;
      setTurns((prev) => [
        ...prev,
        {
          id: turnId,
          userText: text,
          version,
          runId: null,
          status: "starting",
          timeline: [],
          output: undefined,
          error: null,
          totals: null,
          reconnecting: false,
          cancelRequested: false,
        },
      ]);
      try {
        const created = await createRun({
          agent_id: agentId,
          ...(version !== null ? { version } : {}),
          ...(threadId ? { thread_id: threadId } : {}),
          input: { messages: [{ role: "user", content: text }] },
        });
        if (controller.signal.aborted) return;
        setThreadId(created.thread_id);
        updateTurn(turnId, (t) => ({
          ...t,
          runId: created.run_id,
          status: statusAfterCreate(created.status, t.status),
        }));
        await follow(turnId, created.run_id, controller.signal);
      } catch (error) {
        if (controller.signal.aborted) return;
        const parsed = parseAgenticError(error, "Could not start the run.");
        updateTurn(turnId, (t) => ({ ...t, status: "error", error: { code: parsed.code, message: parsed.message } }));
      }
    },
    [agentId, threadId, follow, updateTurn],
  );

  const cancel = useCallback(
    async (turn: Turn) => {
      if (!turn.runId) return;
      updateTurn(turn.id, (t) => ({ ...t, cancelRequested: true }));
      try {
        await cancelRun(turn.runId);
      } catch (error) {
        const parsed = parseAgenticError(error, "Could not cancel the run.");
        // RUN_NOT_ACTIVE: it ended first; the stream reports how.
        if (parsed.code !== "RUN_NOT_ACTIVE") {
          updateTurn(turn.id, (t) => ({ ...t, cancelRequested: false, error: { code: parsed.code, message: parsed.message } }));
        }
      }
    },
    [updateTurn],
  );

  const reset = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setTurns([]);
    setThreadId(null);
  }, []);

  return { turns, threadId, send, cancel, reset };
}
