import { http, HttpResponse } from "msw";
import { describe, expect, test } from "vitest";

import { ApiError, createApi } from "../../api/client";
import { BASE } from "../../test/renderWithTenant";
import { server } from "../../test/server";
import { ConnectionLost, runTurn, type TurnEvent } from "./turn";

const URL = `${BASE}/v1/chat/threads/th-1/messages`;
const api = createApi(BASE, {
  token: () => "token-1",
  tenant: () => "acme",
  refresh: () => Promise.resolve(false),
  signIn: () => undefined,
});

const frame = (id: string, event: string, data: unknown) =>
  `id: ${id}\nevent: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
const CITE = { sentence: 0, chunk_id: "ch-1", document_id: "doc-1", title: "Leave policy" };
const FRAMES = [
  frame("1-0", "status", { stage: "retrieving" }),
  frame("1-1", "status", { stage: "generating" }),
  frame("1-2", "token", { text: "Staff get two days per month." }),
  frame("1-3", "citations", [CITE]),
  frame("1-4", "done", { message_id: "m-2", abstained: null }),
];

/** A streamed body that sends `frames`, then ends, or fails when `fail` is set. */
function streamed(frames: string[], fail = false) {
  const encoder = new TextEncoder();
  let i = 0;
  const body = new ReadableStream<Uint8Array>({
    pull(controller) {
      const next = frames[i++];
      if (next !== undefined) controller.enqueue(encoder.encode(next));
      else if (fail) controller.error(new TypeError("connection reset"));
      else controller.close();
    },
    // Produce only when read: an error then comes after the frames, not over unread ones.
  }, { highWaterMark: 0 });
  return new HttpResponse(body, { headers: { "Content-Type": "text/event-stream" } });
}

interface Seen {
  key: string | null;
  lastEventId: string | null;
  authorization: string | null;
  tenant: string | null;
  body: unknown;
}

/** Answers each request with the next responder, and records what was sent. */
function serve(...responders: (() => Response)[]): Seen[] {
  const seen: Seen[] = [];
  server.use(
    http.post(URL, async ({ request }) => {
      seen.push({
        key: request.headers.get("Idempotency-Key"),
        lastEventId: request.headers.get("Last-Event-ID"),
        authorization: request.headers.get("Authorization"),
        tenant: request.headers.get("X-Tenant"),
        body: await request.json(),
      });
      const respond = responders[seen.length - 1];
      if (!respond) throw new Error("unexpected request");
      return respond();
    }),
  );
  return seen;
}

function turn(signal = new AbortController().signal, delays = [0, 0, 0]) {
  const events: TurnEvent[] = [];
  const result = runTurn({
    api,
    threadId: "th-1",
    content: "How much leave do I get?",
    idempotencyKey: "key-1",
    signal,
    onEvent: (e) => events.push(e),
    delays,
  });
  return { events, result };
}

const types = (events: TurnEvent[]) => events.map((e) => (e.type === "status" ? `status:${e.stage}` : e.type));

describe("runTurn", () => {
  test("sends once with the key, the bearer and the tenant, and reports the events in order", async () => {
    const seen = serve(() => streamed(FRAMES));
    const { events, result } = turn();
    expect(await result).toEqual({ type: "done", messageId: "m-2", abstained: null });
    expect(types(events)).toEqual(["status:retrieving", "status:generating", "token", "citations", "done"]);
    expect(events[3]).toEqual({ type: "citations", items: [CITE] });
    expect(seen).toEqual([
      { key: "key-1", lastEventId: null, authorization: "Bearer token-1", tenant: "acme", body: { content: "How much leave do I get?" } },
    ]);
  });

  test("a connection that fails mid-stream is resumed after the last event, with the same key", async () => {
    const seen = serve(
      () => streamed(FRAMES.slice(0, 2), true),
      () => streamed(FRAMES.slice(2)),
    );
    const { events, result } = turn();
    expect((await result).type).toBe("done");
    expect(seen.map((s) => [s.key, s.lastEventId])).toEqual([["key-1", null], ["key-1", "1-1"]]);
    expect(types(events)).toEqual(["status:retrieving", "status:generating", "token", "citations", "done"]);
  });

  test("a stream the server ends early is resumed too", async () => {
    const seen = serve(
      () => streamed(FRAMES.slice(0, 3)),
      () => streamed(FRAMES.slice(3)),
    );
    expect((await turn().result).type).toBe("done");
    expect(seen.map((s) => s.lastEventId)).toEqual([null, "1-2"]);
  });

  test("a request that never reached the server is sent again with the same key", async () => {
    const seen = serve(
      () => HttpResponse.error(),
      () => streamed(FRAMES),
    );
    expect((await turn().result).type).toBe("done");
    expect(seen.map((s) => [s.key, s.lastEventId])).toEqual([["key-1", null], ["key-1", null]]);
  });

  test("an error event ends the turn and is not retried", async () => {
    const problem = { type: "", title: "Stream lost", status: 503, detail: "The answer stopped before it finished. Send the message again.", code: "stream_lost", trace_id: null };
    const seen = serve(() => streamed([FRAMES[0] ?? "", `event: error\ndata: ${JSON.stringify(problem)}\n\n`]));
    expect(await turn().result).toEqual({ type: "error", problem });
    expect(seen).toHaveLength(1);
  });

  test("a refusal is thrown as an ApiError and not retried", async () => {
    const seen = serve(() =>
      HttpResponse.json({ type: "", title: "Not found", status: 404, detail: "thread not found", code: "not_found", trace_id: null }, { status: 404 }),
    );
    const error: unknown = await turn().result.catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(404);
    expect(seen).toHaveLength(1);
  });

  test("after the last resume it gives up with ConnectionLost", async () => {
    const seen = serve(...Array.from({ length: 4 }, () => () => streamed([FRAMES[0] ?? ""], true)));
    await expect(turn().result).rejects.toBeInstanceOf(ConnectionLost);
    expect(seen).toHaveLength(4);
    expect(seen.slice(1).every((s) => s.lastEventId === "1-0")).toBe(true);
  });

  test("an abort stops it, also while it waits to resume", async () => {
    const seen = serve(() => streamed([FRAMES[0] ?? ""], true));
    const controller = new AbortController();
    const { result } = turn(controller.signal, [60_000]);
    await expect.poll(() => seen.length).toBe(1);
    controller.abort();
    await expect(result).rejects.toThrow();
    expect(seen).toHaveLength(1);
  });

  test("unknown and malformed events are skipped", async () => {
    serve(() =>
      streamed([
        "event: approval_required\ndata: {}\n\n",
        "event: token\ndata: not json\n\n",
        'event: token\ndata: {"text": 3}\n\n',
        'event: citations\ndata: [{"sentence": "0"}]\n\n',
        ...FRAMES.slice(2),
      ]),
    );
    const { events, result } = turn();
    await result;
    expect(types(events)).toEqual(["token", "citations", "done"]);
  });
});
