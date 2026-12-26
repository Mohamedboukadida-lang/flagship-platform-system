// One chat turn over the API's event stream (spec sections 7 and 15, ADR 0011).
import { ApiError, type Api, type Problem } from "../../api/client";
import { readEvents, type SseEvent } from "../../api/sse";
import type { Citation } from "../../api/types";

export type TurnEvent =
  | { type: "status"; stage: string }
  | { type: "token"; text: string }
  | { type: "citations"; items: Citation[] }
  | { type: "done"; messageId: string; abstained: string | null }
  | { type: "error"; problem: Problem };

/** Waits before each resume after a dropped connection. */
export const RESUME_DELAYS_MS = [500, 1000, 2000];

/** The connection dropped and could not be resumed. The turn may still finish on the server. */
export class ConnectionLost extends Error {
  override name = "ConnectionLost";
}

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function isCitation(value: unknown): value is Citation {
  const c = record(value);
  return (
    c !== null &&
    typeof c.sentence === "number" &&
    typeof c.chunk_id === "string" &&
    typeof c.document_id === "string" &&
    typeof c.title === "string"
  );
}

/** The typed event, or null for an event this console does not know or a malformed one. */
export function toTurnEvent(event: SseEvent): TurnEvent | null {
  let data: unknown;
  try {
    data = JSON.parse(event.data);
  } catch {
    return null;
  }
  const fields = record(data);
  switch (event.event) {
    case "status":
      return typeof fields?.stage === "string" ? { type: "status", stage: fields.stage } : null;
    case "token":
      return typeof fields?.text === "string" ? { type: "token", text: fields.text } : null;
    case "citations":
      return Array.isArray(data) && data.every(isCitation) ? { type: "citations", items: data } : null;
    case "done":
      return typeof fields?.message_id === "string"
        ? {
            type: "done",
            messageId: fields.message_id,
            abstained: typeof fields.abstained === "string" ? fields.abstained : null,
          }
        : null;
    case "error":
      return typeof fields?.detail === "string" && typeof fields.code === "string"
        ? { type: "error", problem: fields as unknown as Problem }
        : null;
    default:
      return null;
  }
}

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(signal.reason as Error);
      return;
    }
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(signal.reason as Error);
    };
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

export interface TurnRequest {
  api: Api;
  threadId: string;
  content: string;
  /** Made when the user sends, and kept for every resume of that send. */
  idempotencyKey: string;
  signal: AbortSignal;
  onEvent: (event: TurnEvent) => void;
  delays?: readonly number[];
}

/**
 * Sends the message and reports its events until `done` or `error`, which it returns.
 * A dropped connection is resumed with the same key and `Last-Event-ID`, so the server sends
 * the rest and makes no second answer. A refusal (`ApiError`) is not retried. An `error`
 * event is returned, not retried: sending again is the user's choice, with a new key.
 */
export async function runTurn(request: TurnRequest): Promise<TurnEvent> {
  const { api, threadId, content, idempotencyKey, signal, onEvent } = request;
  const delays = request.delays ?? RESUME_DELAYS_MS;
  let lastId: string | null = null;
  for (let attempt = 0; ; attempt++) {
    try {
      const header: { "Idempotency-Key": string; "Last-Event-ID"?: string } = {
        "Idempotency-Key": idempotencyKey,
      };
      if (lastId !== null) header["Last-Event-ID"] = lastId;
      const { data, error, response } = await api.POST("/v1/chat/threads/{thread_id}/messages", {
        params: { path: { thread_id: threadId }, header },
        body: { content },
        parseAs: "stream",
        signal,
      });
      if (!response.ok || !data) {
        const problem = record(error);
        throw new ApiError(response.status, problem && typeof problem.detail === "string" ? (problem as unknown as Problem) : null);
      }
      for await (const raw of readEvents(data)) {
        if (raw.id !== null) lastId = raw.id;
        const event = toTurnEvent(raw);
        if (!event) continue;
        onEvent(event);
        if (event.type === "done" || event.type === "error") return event;
      }
      // The stream ended before its last event: resume below.
    } catch (error) {
      if (signal.aborted || error instanceof ApiError) throw error;
      // Otherwise the connection failed (fetch rejects with a TypeError): resume.
    }
    const delay = delays[attempt];
    if (delay === undefined) throw new ConnectionLost("The connection to the server was lost.");
    await wait(delay, signal);
  }
}
