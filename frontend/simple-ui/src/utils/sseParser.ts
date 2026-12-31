/**
 * Server-Sent Events parser over a fetch `ReadableStream` (EventSource cannot
 * send an Authorization header). Follows the WHATWG event-stream rules that
 * matter here: `id:`, `event:`, multi-line `data:`, `:` comment lines
 * (keepalives), and a blank line to dispatch.
 */

export interface SseMessage {
  /** Last `id:` seen on the stream (carried over to later events, per spec). */
  id: string | null;
  event: string;
  data: string;
}

export async function readSseStream(
  body: ReadableStream<Uint8Array>,
  onMessage: (message: SseMessage) => void,
  signal?: AbortSignal,
): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let lastId: string | null = null;
  let eventType = "";
  let dataLines: string[] = [];

  const dispatch = () => {
    if (dataLines.length > 0) {
      onMessage({ id: lastId, event: eventType || "message", data: dataLines.join("\n") });
    }
    eventType = "";
    dataLines = [];
  };

  const processLine = (line: string) => {
    if (line === "") {
      dispatch();
      return;
    }
    if (line.startsWith(":")) return;
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") eventType = value;
    else if (field === "data") dataLines.push(value);
    else if (field === "id" && !value.includes("\0")) lastId = value;
  };

  const onAbort = () => {
    void reader.cancel().catch(() => undefined);
  };
  signal?.addEventListener("abort", onAbort);
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let newline = buffer.search(/\r\n|\r|\n/);
      while (newline !== -1) {
        // A trailing CR may be the first half of CRLF split across chunks.
        if (buffer[newline] === "\r" && newline === buffer.length - 1) break;
        const line = buffer.slice(0, newline);
        const sepLength = buffer.startsWith("\r\n", newline) ? 2 : 1;
        buffer = buffer.slice(newline + sepLength);
        processLine(line);
        newline = buffer.search(/\r\n|\r|\n/);
      }
    }
    // Whatever is left in the buffer is an event without its terminating blank
    // line, which the spec says to discard.
  } finally {
    signal?.removeEventListener("abort", onAbort);
    reader.releaseLock();
  }
}
