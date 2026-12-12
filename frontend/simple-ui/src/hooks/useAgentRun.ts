import { useCallback, useEffect, useRef, useState } from "react";
import {
  cancelRun,
  createRun,
  getRun,
  readRunEvents,
  RunStreamHttpError,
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
import { parseAgenticError } from "../utils/agenticErrors";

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

const TERMINAL_EVENTS = new Set(["run.completed", "run.failed", "run.cancelled"]);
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

export function applyEvent(turn: Turn, message: SseMessage): Turn {
  let data: unknown;
  try {
    data = JSON.parse(message.data);
  } catch {
    return turn;
  }
  const seq = message.id;
  switch (message.event) {
    case "run.started": {
      const parsed = runStartedEventSchema.safeParse(data);
      if (!parsed.success) return turn;
      return {
        ...turn,
        status: "running",
        timeline: [...turn.timeline, { kind: "started", seq, version: parsed.data.version }],
      };
    }
    case "step.llm.completed": {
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
    case "step.tool.started":
    case "step.tool.completed": {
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
        latencyMs: message.event === "step.tool.completed" ? (d.latency_ms ?? null) : null,
      };
      // One row per tool call: completion replaces its "started" row.
      const index = turn.timeline.findIndex((t) => t.kind === "tool" && t.toolCallId === d.tool_call_id);
      const timeline =
        index === -1 ? [...turn.timeline, item] : turn.timeline.map((t, i) => (i === index ? item : t));
      return { ...turn, status: "running", timeline };
    }
    case "message.delta": {
      const parsed = messageDeltaEventSchema.safeParse(data);
      if (!parsed.success) return turn;
      return { ...turn, timeline: [...turn.timeline, { kind: "message", seq, content: parsed.data.content }] };
    }
    case "run.completed":
    case "run.failed":
    case "run.cancelled": {
      const parsed = runTerminalEventSchema.safeParse(data);
      const d = parsed.success ? parsed.data : null;
      const fallback: TurnStatus =
        message.event === "run.completed" ? "completed" : message.event === "run.cancelled" ? "cancelled" : "failed";
      const status = (d?.status && ["completed", "failed", "cancelled", "expired"].includes(d.status)
        ? d.status
        : fallback) as TurnStatus;
      return {
        ...turn,
        status,
        output: d?.output ?? turn.output,
        totals: d?.totals ?? turn.totals,
        error: d?.error ? { code: d.error.code ?? null, message: d.error.message ?? "Run failed." } : turn.error,
      };
    }
    default:
      return turn;
  }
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
      let lastEventId: string | null = null;
      let terminal = false;
      let failures = 0;
      const onMessage = (message: SseMessage) => {
        if (message.id) lastEventId = message.id;
        failures = 0;
        if (TERMINAL_EVENTS.has(message.event)) terminal = true;
        updateTurn(turnId, (t) => ({ ...applyEvent(t, message), reconnecting: false }));
      };

      while (!terminal && !signal.aborted) {
        try {
          await readRunEvents(runId, lastEventId, onMessage, signal);
          if (terminal || signal.aborted) break;
          // Closed without a terminal event: the run may have ended between reads.
          failures += 1;
        } catch (error) {
          if (signal.aborted) return;
          if (error instanceof RunStreamHttpError && error.status >= 400 && error.status < 500 && error.status !== 429) {
            updateTurn(turnId, (t) => ({
              ...t,
              status: "error",
              reconnecting: false,
              error: { code: error.code, message: error.message },
            }));
            return;
          }
          failures += 1;
        }
        if (failures > MAX_RECONNECTS) break;
        updateTurn(turnId, (t) => ({ ...t, reconnecting: true }));
        await wait(Math.min(1000 * 2 ** (failures - 1), 10_000), signal);
      }
      if (signal.aborted) return;

      // Final state and totals from the run itself (also covers a stream we could not resume).
      try {
        const run = await getRun(runId);
        updateTurn(turnId, (t) => {
          const status = (["completed", "failed", "cancelled", "expired"].includes(run.status)
            ? run.status
            : terminal
              ? t.status
              : "error") as TurnStatus;
          return {
            ...t,
            status,
            reconnecting: false,
            totals: run.totals,
            output: run.output ?? t.output,
            error:
              run.error
                ? { code: run.error.code ?? null, message: run.error.message ?? "Run failed." }
                : status === "error"
                  ? { code: null, message: "Lost the connection to the run's event stream." }
                  : t.error,
          };
        });
      } catch (error) {
        const parsed = parseAgenticError(error, "Could not load the run's totals.");
        updateTurn(turnId, (t) => ({
          ...t,
          reconnecting: false,
          status: terminal ? t.status : "error",
          error: terminal ? t.error : { code: parsed.code, message: parsed.message },
        }));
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
        setThreadId(created.thread_id);
        updateTurn(turnId, (t) => ({
          ...t,
          runId: created.run_id,
          status: created.status === "running" ? "running" : t.status === "starting" ? "queued" : t.status,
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
