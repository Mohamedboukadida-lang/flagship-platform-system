import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { Route, Routes, useLocation } from "react-router";
import { describe, expect, test } from "vitest";

import type { Citation, Message, Thread } from "../../api/types";
import { BASE, renderWithTenant } from "../../test/renderWithTenant";
import { server } from "../../test/server";
import { ChatPage } from "./index";
import { titleFrom } from "./title";

const T1: Thread = { id: "th-1", title: "Leave", created_at: "2026-12-20T09:00:00Z", updated_at: "2026-12-26T09:00:00Z" };
const T2: Thread = { id: "th-2", title: "", created_at: "2026-12-19T09:00:00Z", updated_at: "2026-12-25T09:00:00Z" };
const LEAVE: Citation = { sentence: 0, chunk_id: "ch-1", document_id: "doc-1", title: "Leave policy" };
const CANTEEN: Citation = { sentence: 1, chunk_id: "ch-2", document_id: "doc-2", title: "Canteen" };
const QUESTION = "How much leave do I get?";

function msg(id: string, role: "user" | "assistant", content: string, extra: Partial<Message> = {}): Message {
  return { id, role, content, created_at: "2026-12-26T09:00:00Z", sentences: [], citations: [], ...extra };
}

const ANSWER = msg("m-2", "assistant", "Staff get two days per month. Lunch is at noon. It accrues monthly.", {
  sentences: ["Staff get two days per month.", "Lunch is at noon.", "It accrues monthly."],
  citations: [LEAVE, CANTEEN, { ...LEAVE, sentence: 2 }],
});

const frame = (id: string, event: string, data: unknown) => `id: ${id}\nevent: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

/** A gate a test opens to let the rest of a stream through. */
function gate() {
  let open: () => void = () => undefined;
  const opened = new Promise<void>((resolve) => {
    open = resolve;
  });
  return { open, opened };
}

/** Set by fakeChat: stores the answer, as the API does just before it sends `done`. */
let storeAnswer: () => void = () => undefined;

/** A streamed body: `before` at once, then `after` once `wait` resolves; fails or ends after. */
function streamed(before: string[], { wait, after = [], fail = false }: { wait?: Promise<void>; after?: string[]; fail?: boolean } = {}) {
  const encoder = new TextEncoder();
  const queue = [...before];
  let waited = !wait;
  return new HttpResponse(
    new ReadableStream<Uint8Array>(
      {
        async pull(controller) {
          if (queue.length === 0 && !waited) {
            await wait;
            waited = true;
            queue.push(...after);
          }
          const next = queue.shift();
          if (next?.includes("\nevent: done\n")) storeAnswer();
          if (next !== undefined) controller.enqueue(encoder.encode(next));
          else if (fail) controller.error(new TypeError("connection reset"));
          else controller.close();
        },
      },
      { highWaterMark: 0 },
    ),
    { headers: { "Content-Type": "text/event-stream" } },
  );
}

function answerFrames(answer: Message, from = 2) {
  const sentences = answer.sentences ?? [];
  return [
    ...sentences.map((s, i) => frame(`1-${String(from + i)}`, "token", { text: (i ? " " : "") + s })),
    frame(`1-${String(from + sentences.length)}`, "citations", answer.citations),
    frame(`1-${String(from + sentences.length + 1)}`, "done", { message_id: answer.id, abstained: null }),
  ];
}

interface Post {
  thread: string;
  key: string | null;
  lastEventId: string | null;
  content: string;
  signal: AbortSignal;
}

interface FakeChat {
  threads?: Thread[];
  history?: Record<string, Message[]>;
  /** The response to the n-th message POST, counting from 1. */
  respond?: (post: Post, n: number) => Response;
  /** Stored when a stream sends `done`; null for none. */
  answer?: Message | null;
}

const fullTurn = () =>
  streamed([frame("1-0", "status", { stage: "retrieving" }), frame("1-1", "status", { stage: "generating" }), ...answerFrames(ANSWER)]);

/** The chat API: threads, history, and a turn per POST that `respond` streams. */
function fakeChat({ threads = [T1, T2], history = {}, respond = fullTurn, answer = ANSWER }: FakeChat = {}) {
  const posts: Post[] = [];
  const created: { title: string; key: string | null }[] = [];
  const listed: string[] = [];
  server.use(
    http.get(`${BASE}/v1/chat/threads`, () => HttpResponse.json({ items: threads, next_cursor: null })),
    http.post(`${BASE}/v1/chat/threads`, async ({ request }) => {
      const body = (await request.json()) as { title: string };
      created.push({ title: body.title, key: request.headers.get("Idempotency-Key") });
      const thread = { ...T1, id: "th-new", title: body.title };
      threads = [thread, ...threads];
      return HttpResponse.json(thread, { status: 201 });
    }),
    http.get(`${BASE}/v1/chat/threads/:id/messages`, ({ params }) => {
      const id = String(params.id);
      listed.push(id);
      if (!threads.some((t) => t.id === id)) return HttpResponse.json({ status: 404, detail: "thread not found", code: "not_found", title: "Not found", type: "", trace_id: null }, { status: 404 });
      return HttpResponse.json({ items: history[id] ?? [], next_cursor: null });
    }),
    http.post(`${BASE}/v1/chat/threads/:id/messages`, async ({ request, params }) => {
      const id = String(params.id);
      const content = ((await request.json()) as { content: string }).content;
      const post = { thread: id, key: request.headers.get("Idempotency-Key"), lastEventId: request.headers.get("Last-Event-ID"), content, signal: request.signal };
      posts.push(post);
      // Like the API: a new key stores the question before the first event.
      if (!posts.slice(0, -1).some((p) => p.key === post.key)) {
        history[id] = [...(history[id] ?? []), msg(`q-${String(posts.length)}`, "user", content)];
      }
      const response = respond(post, posts.length);
      return response;
    }),
  );
  storeAnswer = () => {
    const thread = posts.at(-1)?.thread;
    if (answer && thread) history[thread] = [...(history[thread] ?? []), answer];
  };
  return { posts, created, listed, history };
}

function Where() {
  return <p data-testid="address">{useLocation().pathname}</p>;
}

const page = (path = "/chat/th-1", permissions?: string[]) =>
  renderWithTenant(
    <Routes>
      <Route path="/chat/:threadId?" element={<><ChatPage /><Where /></>} />
    </Routes>,
    { path, permissions },
  );

const composer = () => screen.getByLabelText("Message");

async function firstMarker(name: string): Promise<HTMLElement> {
  const [marker] = await screen.findAllByRole("button", { name });
  if (!marker) throw new Error(`no marker named ${name}`);
  return marker;
}
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

describe("the chat list", () => {
  test("loading, then content", async () => {
    fakeChat({ history: { "th-1": [] } });
    server.use(http.get(`${BASE}/v1/chat/threads`, async () => {
      await delay(50);
      return HttpResponse.json({ items: [T1, T2], next_cursor: null });
    }));
    page();
    expect(screen.getByText("Loading chats…")).toBeInTheDocument();
    const nav = await screen.findByRole("navigation", { name: "Chats" });
    expect(await within(nav).findByRole("link", { name: "Leave" })).toHaveAttribute("aria-current", "page");
    expect(within(nav).getByRole("link", { name: "Untitled chat" })).toHaveAttribute("href", "/chat/th-2");
  });

  test("empty", async () => {
    fakeChat({ threads: [] });
    page("/chat");
    expect(await screen.findByText("No chats yet.")).toBeInTheDocument();
  });

  test("error, then a retry that works", async () => {
    fakeChat();
    let calls = 0;
    server.use(http.get(`${BASE}/v1/chat/threads`, () => (++calls === 1 ? new HttpResponse(null, { status: 503 }) : HttpResponse.json({ items: [T1], next_cursor: null }))));
    page("/chat");
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("link", { name: "Leave" })).toBeInTheDocument();
  });
});

describe("a chat's messages", () => {
  test("loading, then the question and the answer with each sentence's sources", async () => {
    fakeChat({ history: { "th-1": [msg("m-1", "user", QUESTION), ANSWER] } });
    server.use(http.get(`${BASE}/v1/chat/threads/th-1/messages`, async () => {
      await delay(50);
      return HttpResponse.json({ items: [msg("m-1", "user", QUESTION), ANSWER], next_cursor: null });
    }));
    page();
    expect(screen.getByText("Loading the chat…")).toBeInTheDocument();
    const answer = await screen.findByRole("article", { name: "Answer" });
    expect(screen.getByRole("article", { name: "You" })).toHaveTextContent(QUESTION);
    // Sources are numbered by first use; a passage cited twice keeps its number.
    expect(within(answer).getByRole("paragraph").textContent).toBe(
      "Staff get two days per month.1 Lunch is at noon.2 It accrues monthly.1",
    );
    expect(within(answer).getAllByRole("button", { name: /^Source/ }).map((b) => b.getAttribute("aria-label"))).toEqual([
      "Source 1: Leave policy",
      "Source 2: Canteen",
      "Source 1: Leave policy",
    ]);
  });

  test("an answer stored without sentences shows as one block with its sources after it", async () => {
    // Two sentences cited the same passage: without sentences it is listed once.
    const old = msg("m-2", "assistant", "Staff get two days per month.", { citations: [LEAVE, { ...LEAVE, sentence: 1 }, CANTEEN] });
    fakeChat({ history: { "th-1": [msg("m-1", "user", QUESTION), old] } });
    page();
    const answer = await screen.findByRole("article", { name: "Answer" });
    expect(within(answer).getByRole("paragraph").textContent).toBe("Staff get two days per month.12");
  });

  test("empty: a new chat says what to do", async () => {
    fakeChat();
    page("/chat");
    expect(await screen.findByText(/Ask a question about your documents/)).toBeInTheDocument();
  });

  test("error, then a retry that works", async () => {
    fakeChat();
    let calls = 0;
    server.use(http.get(`${BASE}/v1/chat/threads/th-1/messages`, () =>
      ++calls === 1 ? new HttpResponse(null, { status: 500 }) : HttpResponse.json({ items: [msg("m-1", "user", QUESTION)], next_cursor: null }),
    ));
    page();
    expect(await screen.findByText("The chat could not be loaded.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("article", { name: "You" })).toBeInTheDocument();
  });

  test("a chat that does not exist, or is someone else's, is not found", async () => {
    fakeChat();
    page("/chat/th-missing");
    expect(await screen.findByText("This chat could not be found.")).toBeInTheDocument();
  });

  test("a long chat is read page by page", async () => {
    fakeChat();
    const cursors: (string | null)[] = [];
    server.use(http.get(`${BASE}/v1/chat/threads/th-1/messages`, ({ request }) => {
      const cursor = new URL(request.url).searchParams.get("cursor");
      cursors.push(cursor);
      return cursor
        ? HttpResponse.json({ items: [ANSWER], next_cursor: null })
        : HttpResponse.json({ items: [msg("m-1", "user", QUESTION)], next_cursor: "m-1" });
    }));
    page();
    expect(await screen.findByRole("article", { name: "Answer" })).toBeInTheDocument();
    expect(cursors).toEqual([null, "m-1"]);
  });
});

describe("a source's passage", () => {
  function withPassage(response: () => Response | Promise<Response>) {
    fakeChat({ history: { "th-1": [msg("m-1", "user", QUESTION), ANSWER] } });
    server.use(http.get(`${BASE}/v1/documents/doc-1/chunks/ch-1`, response));
  }

  test("opens with the passage, and Escape closes it and returns focus", async () => {
    withPassage(async () => {
      await delay(30);
      return HttpResponse.json({ chunk_id: "ch-1", document_id: "doc-1", title: "Leave policy", heading_path: "Leave > Full-time", content: "Full-time staff get two days of leave per month.", version: 1, current: true });
    });
    page();
    const marker = await firstMarker("Source 1: Leave policy");
    await userEvent.click(marker);
    expect(marker).toHaveAttribute("aria-expanded", "true");
    const dialog = screen.getByRole("dialog", { name: "Source 1: Leave policy" });
    expect(dialog).toHaveFocus();
    expect(within(dialog).getByText("Loading the passage…")).toBeInTheDocument();
    expect(await within(dialog).findByText("Full-time staff get two days of leave per month.")).toBeInTheDocument();
    expect(within(dialog).getByText("Leave > Full-time")).toBeInTheDocument();
    expect(within(dialog).queryByText(/newer version/)).not.toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(marker).toHaveFocus();
    expect(marker).toHaveAttribute("aria-expanded", "false");
  });

  test("a passage from an older version says so", async () => {
    withPassage(() => HttpResponse.json({ chunk_id: "ch-1", document_id: "doc-1", title: "Leave policy", heading_path: "", content: "Old text.", version: 1, current: false }));
    page();
    await userEvent.click(await firstMarker("Source 1: Leave policy"));
    expect(await screen.findByText(/The document has a newer version/)).toBeInTheDocument();
  });

  test("a source that is gone says so", async () => {
    withPassage(() => HttpResponse.json({ status: 404, detail: "passage not visible", code: "not_found", title: "Not found", type: "", trace_id: null }, { status: 404 }));
    page();
    await userEvent.click(await firstMarker("Source 1: Leave policy"));
    expect(await screen.findByText(/This source is no longer available/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});

describe("asking", () => {
  test("Enter sends with a new key; the stage shows until the checked answer arrives; history then has it", async () => {
    const release = gate();
    const chat = fakeChat({
      history: { "th-1": [] },
      respond: () => streamed([frame("1-0", "status", { stage: "retrieving" }), frame("1-1", "status", { stage: "generating" })], { wait: release.opened, after: answerFrames(ANSWER) }),
    });
    page();
    await screen.findByText(/Ask a question/);
    await userEvent.type(composer(), `${QUESTION}{Enter}`);
    expect(composer()).toHaveValue("");
    expect(await screen.findByRole("status")).toHaveTextContent("Writing and checking the answer…");
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    // The question shows once: first from the turn, then from history.
    await waitFor(() => { expect(chat.listed.length).toBeGreaterThanOrEqual(2); });
    expect(screen.getAllByRole("article", { name: "You" })).toHaveLength(1);
    expect(chat.posts).toHaveLength(1);
    expect(chat.posts[0]?.key).toMatch(UUID);
    expect(chat.posts[0]?.content).toBe(QUESTION);

    act(() => { release.open(); });
    const answer = await screen.findByRole("button", { name: "Helpful" }); // only stored answers have feedback
    expect(answer).toBeInTheDocument();
    expect(screen.getAllByRole("article", { name: "You" })).toHaveLength(1);
    expect(screen.getAllByRole("article", { name: "Answer" })).toHaveLength(1);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  test("the answer is read out through a live region while it arrives", async () => {
    const release = gate();
    fakeChat({ history: { "th-1": [] }, answer: null, respond: () => streamed([frame("1-0", "status", { stage: "retrieving" }), ...answerFrames(ANSWER).slice(0, 4)], { wait: release.opened }) });
    page();
    await screen.findByText(/Ask a question/);
    await userEvent.type(composer(), `${QUESTION}{Enter}`);
    const draft = await screen.findByRole("article", { name: "Answer" });
    // Exact text: one space between sentences (the API sends each after the first with one).
    await waitFor(() => { expect(draft.querySelector("[aria-live=polite]")?.textContent).toBe("Staff get two days per month.1 Lunch is at noon.2 It accrues monthly.1"); });
    expect(draft).toHaveAttribute("aria-busy", "true");
    act(() => { release.open(); });
  });

  test("Shift+Enter starts a new line, and a blank message is not sent", async () => {
    const chat = fakeChat({ history: { "th-1": [] } });
    page();
    await screen.findByText(/Ask a question/);
    await userEvent.type(composer(), "   {Enter}");
    await userEvent.type(composer(), "line one{Shift>}{Enter}{/Shift}line two");
    expect(composer()).toHaveValue("   line one\nline two");
    expect(chat.posts).toHaveLength(0);
    expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
  });

  test("from a new chat: the chat is created with a title and a key, opened, then asked", async () => {
    const chat = fakeChat();
    page("/chat");
    await screen.findByText(/Ask a question/);
    await userEvent.type(composer(), `${QUESTION}{Enter}`);
    await waitFor(() => { expect(screen.getByTestId("address")).toHaveTextContent("/chat/th-new"); });
    expect(chat.created).toEqual([{ title: QUESTION, key: expect.stringMatching(UUID) as string }]);
    await waitFor(() => { expect(chat.posts.map((p) => p.thread)).toEqual(["th-new"]); });
    expect(await screen.findByRole("button", { name: "Helpful" })).toBeInTheDocument();
  });

  test("a chat that cannot be created keeps the question in the composer", async () => {
    const chat = fakeChat();
    server.use(http.post(`${BASE}/v1/chat/threads`, () => new HttpResponse(null, { status: 500 })));
    page("/chat");
    await screen.findByText(/Ask a question/);
    await userEvent.type(composer(), `${QUESTION}{Enter}`);
    expect(await screen.findByRole("alert")).toHaveTextContent("The chat could not be started.");
    expect(composer()).toHaveValue(QUESTION);
    expect(chat.posts).toHaveLength(0);
  });

  test("a lost stream says so; Send again asks with a new key", async () => {
    const lost = { type: "", title: "Stream lost", status: 503, detail: "The answer stopped before it finished. Send the message again.", code: "stream_lost", trace_id: null };
    const chat = fakeChat({
      history: { "th-1": [] },
      respond: (_post, n) =>
        n === 1
          ? streamed([frame("1-0", "status", { stage: "retrieving" }), `event: error\ndata: ${JSON.stringify(lost)}\n\n`])
          : streamed([frame("2-0", "status", { stage: "retrieving" }), ...answerFrames(ANSWER)]),
    });
    page();
    await screen.findByText(/Ask a question/);
    await userEvent.type(composer(), `${QUESTION}{Enter}`);
    expect(await screen.findByRole("alert")).toHaveTextContent("The answer stopped before it finished.");
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled(); // composer empty
    await userEvent.click(screen.getByRole("button", { name: "Send again" }));
    expect(await screen.findByRole("button", { name: "Helpful" })).toBeInTheDocument();
    expect(chat.posts).toHaveLength(2);
    expect(chat.posts[1]?.key).toMatch(UUID);
    expect(chat.posts[1]?.key).not.toBe(chat.posts[0]?.key);
    expect(chat.posts[1]?.lastEventId).toBeNull();
    expect(chat.posts.map((p) => p.content)).toEqual([QUESTION, QUESTION]);
  });

  test("a dropped connection is resumed with the same key after the last event", async () => {
    const chat = fakeChat({
      history: { "th-1": [] },
      respond: (_post, n) =>
        n === 1
          ? streamed([frame("1-0", "status", { stage: "retrieving" }), frame("1-1", "status", { stage: "generating" })], { fail: true })
          : streamed(answerFrames(ANSWER)),
    });
    page();
    await screen.findByText(/Ask a question/);
    await userEvent.type(composer(), `${QUESTION}{Enter}`);
    await waitFor(() => { expect(chat.posts).toHaveLength(2); }, { timeout: 3000 });
    expect(await screen.findByRole("button", { name: "Helpful" })).toBeInTheDocument();
    expect(chat.posts.map((p) => [p.key, p.lastEventId])).toEqual([[chat.posts[0]?.key, null], [chat.posts[0]?.key, "1-1"]]);
    expect(screen.getAllByRole("article", { name: "You" })).toHaveLength(1);
  });

  test("a refused message says why and offers to send again", async () => {
    fakeChat({
      history: { "th-1": [] },
      respond: () => HttpResponse.json({ type: "", title: "Too many requests", status: 429, detail: "rate limit reached; try again in a minute", code: "rate_limited", trace_id: null }, { status: 429 }),
    });
    page();
    await screen.findByText(/Ask a question/);
    await userEvent.type(composer(), `${QUESTION}{Enter}`);
    expect(await screen.findByRole("alert")).toHaveTextContent("Rate limit reached; try again in a minute.");
    expect(screen.getByRole("button", { name: "Send again" })).toBeInTheDocument();
  });

  test("opening another chat stops following the answer", async () => {
    const release = gate();
    const chat = fakeChat({ history: { "th-1": [], "th-2": [] }, respond: () => streamed([frame("1-0", "status", { stage: "retrieving" })], { wait: release.opened }) });
    page();
    await screen.findByText(/Ask a question/);
    await userEvent.type(composer(), `${QUESTION}{Enter}`);
    expect(await screen.findByRole("status")).toHaveTextContent("Searching your documents…");
    await userEvent.click(screen.getByRole("link", { name: "Untitled chat" }));
    await waitFor(() => { expect(chat.posts[0]?.signal.aborted).toBe(true); });
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled(); // empty, not busy
    await userEvent.type(composer(), "x");
    expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
    release.open();
  });
});

describe("feedback", () => {
  test("Helpful sends up and shows as pressed; a failure is reported", async () => {
    fakeChat({ history: { "th-1": [msg("m-1", "user", QUESTION), ANSWER] } });
    const ratings: unknown[] = [];
    let fail = false;
    server.use(http.post(`${BASE}/v1/messages/m-2/feedback`, async ({ request }) => {
      ratings.push(await request.json());
      return fail ? new HttpResponse(null, { status: 500 }) : new HttpResponse(null, { status: 204 });
    }));
    page();
    const helpful = await screen.findByRole("button", { name: "Helpful" });
    await userEvent.click(helpful);
    await waitFor(() => { expect(helpful).toHaveAttribute("aria-pressed", "true"); });
    expect(screen.getByRole("button", { name: "Not helpful" })).toHaveAttribute("aria-pressed", "false");
    fail = true;
    await userEvent.click(screen.getByRole("button", { name: "Not helpful" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The feedback could not be saved.");
    expect(helpful).toHaveAttribute("aria-pressed", "true");
    expect(ratings).toEqual([{ rating: "up" }, { rating: "down" }]);
  });
});

test("a new chat's title is the start of its question, on one line", () => {
  expect(titleFrom("  How much\nleave   do I get? ")).toBe("How much leave do I get?");
  const long = titleFrom("word ".repeat(40));
  expect(long.length).toBeLessThanOrEqual(80);
  expect(long.endsWith("…")).toBe(true);
});
