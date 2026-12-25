/// <reference types="jest" />

import { applyEvent, type Turn } from "../../src/hooks/useAgentRun";

const turn = (): Turn => ({
  id: 1,
  userText: "hi",
  version: 1,
  runId: "r1",
  status: "running",
  timeline: [],
  output: undefined,
  error: null,
  totals: null,
  reconnecting: false,
  cancelRequested: false,
});

const toolEvent = (event: string, id: string, data: Record<string, unknown>) =>
  ({ id, event, data: JSON.stringify({ tool_call_id: "c1", exposed_name: "get_usage", ...data }) });

describe("applyEvent tool steps", () => {
  it("keeps the tool's error code on the completed row", () => {
    let t = applyEvent(turn(), toolEvent("step.tool.started", "3", { status: "started" }));
    t = applyEvent(t, toolEvent("step.tool.completed", "4", { status: "error", error_code: "TOOL_BLOCKED", latency_ms: 0 }));
    expect(t.timeline).toEqual([
      { kind: "tool", seq: "4", toolCallId: "c1", name: "get_usage", status: "error", errorCode: "TOOL_BLOCKED", latencyMs: 0 },
    ]);
  });

  it("has no error code for a successful call", () => {
    const t = applyEvent(turn(), toolEvent("step.tool.completed", "4", { status: "ok", error_code: null, latency_ms: 12 }));
    expect(t.timeline[0]).toMatchObject({ status: "ok", errorCode: null, latencyMs: 12 });
  });
});
