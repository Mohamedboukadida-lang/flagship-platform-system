import { describe, expect, test } from "vitest";

import { readEvents, type SseEvent } from "./sse";

function body(...chunks: (string | Uint8Array)[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(typeof chunk === "string" ? encoder.encode(chunk) : chunk);
      controller.close();
    },
  });
}

async function all(stream: ReadableStream<Uint8Array>): Promise<SseEvent[]> {
  const events: SseEvent[] = [];
  for await (const event of readEvents(stream)) events.push(event);
  return events;
}

describe("readEvents", () => {
  test("reads the API's frames: id, event and one data line", async () => {
    expect(
      await all(body('id: 1-0\nevent: status\ndata: {"stage": "retrieving"}\n\nid: 1-1\nevent: done\ndata: {}\n\n')),
    ).toEqual([
      { id: "1-0", event: "status", data: '{"stage": "retrieving"}' },
      { id: "1-1", event: "done", data: "{}" },
    ]);
  });

  test("a frame split across reads, anywhere, comes out whole", async () => {
    const frame = 'id: 7-3\nevent: token\ndata: {"text": "Staff get two days."}\n\n';
    for (let cut = 1; cut < frame.length; cut++) {
      expect(await all(body(frame.slice(0, cut), frame.slice(cut)))).toEqual([
        { id: "7-3", event: "token", data: '{"text": "Staff get two days."}' },
      ]);
    }
  });

  test("a character split across reads stays whole", async () => {
    const bytes = new TextEncoder().encode('event: token\ndata: {"text": "für 🙂"}\n\n');
    const emoji = bytes.indexOf(0xf0); // the first byte of the four-byte emoji
    expect(await all(body(bytes.slice(0, emoji + 2), bytes.slice(emoji + 2)))).toEqual([
      { id: null, event: "token", data: '{"text": "für 🙂"}' },
    ]);
  });

  test("keep-alive comments are skipped; the last id carries over", async () => {
    expect(await all(body(": keep-alive\n\nid: 2-0\nevent: a\ndata: 1\n\n: keep-alive\n\nevent: b\ndata: 2\n\n"))).toEqual([
      { id: "2-0", event: "a", data: "1" },
      { id: "2-0", event: "b", data: "2" },
    ]);
  });

  test("CRLF line ends, several data lines, no space after the colon, default event", async () => {
    expect(await all(body("data:first\r\ndata: second\r\n\r\n"))).toEqual([
      { id: null, event: "message", data: "first\nsecond" },
    ]);
  });

  test("a frame cut off by the end of the stream is dropped", async () => {
    expect(await all(body("id: 1-0\nevent: a\ndata: 1\n\nid: 1-1\nevent: b\ndata: 2\n"))).toEqual([
      { id: "1-0", event: "a", data: "1" },
    ]);
  });

  test("an error in the connection reaches the reader", async () => {
    // Erroring at once would discard the queued frame (Streams spec), so fail on the second read.
    let reads = 0;
    const failing = new ReadableStream<Uint8Array>({
      pull(controller) {
        if (reads++ === 0) controller.enqueue(new TextEncoder().encode("event: a\ndata: 1\n\n"));
        else controller.error(new TypeError("network error"));
      },
    });
    const seen: string[] = [];
    await expect(async () => {
      for await (const event of readEvents(failing)) seen.push(event.event);
    }).rejects.toThrow("network error");
    expect(seen).toEqual(["a"]);
  });
});
