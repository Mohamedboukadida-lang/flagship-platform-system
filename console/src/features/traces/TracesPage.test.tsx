import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { Route, Routes, useLocation } from "react-router";
import { describe, expect, test } from "vitest";

import type { Candidate, Span, Trace, TraceSummary } from "../../api/types";
import { BASE, MEMBER, renderWithTenant } from "../../test/renderWithTenant";
import { server } from "../../test/server";
import { TracesPage } from "./index";
import { treeOrder } from "./spans";

const ADMIN = [...MEMBER, "traces:read", "traces:promote"];
const ID = "a".repeat(32);

function summary(extra: Partial<TraceSummary> = {}): TraceSummary {
  return {
    trace_id: ID,
    name: "POST /v1/chat/threads/{thread_id}/messages",
    started_at: "2026-12-28T10:00:00Z",
    duration_ms: 1000,
    span_count: 4,
    status: "ok",
    purposes: ["rag.answer"],
    failures: [{ code: "WRONG_ANSWER", span_id: "0000000000000002" }],
    first_failure: { code: "WRONG_ANSWER", span_id: "0000000000000002" },
    input_tokens: 120,
    output_tokens: 30,
    cost_usd: 0.0015,
    ...extra,
  };
}

function span(id: number, name: string, parent: number | null, offset: number, duration: number, extra: Partial<Span> = {}): Span {
  const hex = (n: number) => n.toString(16).padStart(16, "0");
  return {
    span_id: hex(id),
    parent_span_id: parent === null ? null : hex(parent),
    name,
    kind: "internal",
    started_at: "2026-12-28T10:00:00Z",
    offset_ms: offset,
    duration_ms: duration,
    status: "unset",
    failure_code: null,
    failures: [],
    input_tokens: null,
    output_tokens: null,
    cost_usd: null,
    attributes: {},
    events: [],
    ...extra,
  };
}

const SPANS: Span[] = [
  span(1, "POST /v1/chat/threads/{thread_id}/messages", null, 0, 30, { kind: "server" }),
  span(2, "chat.turn", 1, 20, 900, { failures: ["WRONG_ANSWER"], attributes: { "app.thread.id": "th-1", "app.retrieval.candidates": 12 } }),
  span(4, "llm.complete", 2, 300, 600, { input_tokens: 120, output_tokens: 30, cost_usd: 0.0015, attributes: { "app.llm.purpose": "rag.answer" } }),
  span(3, "rag.rerank", 2, 100, 50, { events: [{ name: "candidates.cut", offset_ms: 10, attributes: { kept: 5 } }] }),
];

const TRACE: Trace = { ...summary(), spans: SPANS, truncated: false };

/** The i-th element, which the test expects to exist. */
function nth(elements: HTMLElement[], i: number): HTMLElement {
  const element = elements[i];
  if (!element) throw new Error(`no element ${String(i)}`);
  return element;
}

function Where() {
  const location = useLocation();
  return <output aria-label="Address">{location.pathname + location.search}</output>;
}

const page = (path = "/traces", permissions = ADMIN) =>
  renderWithTenant(
    <Routes>
      <Route path="/traces/:traceId?" element={<><TracesPage /><Where /></>} />
    </Routes>,
    { path, permissions },
  );

function traces(...pages: TraceSummary[][]) {
  const queries: URLSearchParams[] = [];
  server.use(
    http.get(`${BASE}/v1/traces`, ({ request }) => {
      const query = new URL(request.url).searchParams;
      queries.push(query);
      const index = Number(query.get("cursor") ?? 0);
      return HttpResponse.json({ items: pages[index] ?? [], next_cursor: index + 1 < pages.length ? String(index + 1) : null });
    }),
  );
  return queries;
}

function trace(body: Trace = TRACE) {
  server.use(http.get(`${BASE}/v1/traces/:id`, () => HttpResponse.json(body)));
}

describe("the trace list", () => {
  test("loading, then content with failures, tokens and cost", async () => {
    server.use(http.get(`${BASE}/v1/traces`, async () => {
      await delay(50);
      return HttpResponse.json({
        items: [
          summary({ failures: [{ code: "PROVIDER_ERROR", span_id: "0000000000000004" }, { code: "PROVIDER_ERROR", span_id: "0000000000000002" }] }),
          summary({ trace_id: "b".repeat(32), name: "POST /v1/documents", purposes: [], failures: [], first_failure: null, input_tokens: 0, output_tokens: 0, cost_usd: 0, duration_ms: 12_400 }),
        ],
        next_cursor: null,
      });
    }));
    page();
    expect(screen.getByText("Loading traces…")).toHaveAttribute("role", "status");
    const table = await screen.findByRole("table", { name: "Traces, newest first" });
    const listed = within(table).getAllByRole("row").slice(1);
    const [first, second] = [nth(listed, 0), nth(listed, 1)];
    expect(first).toHaveTextContent("rag.answer");
    expect(first).toHaveTextContent("1.00 s");
    expect(first).toHaveTextContent("150");
    expect(first).toHaveTextContent("$0.0015");
    expect(within(first).getAllByText("PROVIDER_ERROR")).toHaveLength(1); // once per code
    expect(second).toHaveTextContent("12.4 s");
    expect(second).toHaveTextContent("$0.00");
    expect(second).toHaveTextContent("None");
  });

  test("empty: says when traces appear", async () => {
    traces([]);
    page();
    expect(await screen.findByText(/No traces yet/)).toBeInTheDocument();
  });

  test("error, then a retry that works", async () => {
    let calls = 0;
    server.use(http.get(`${BASE}/v1/traces`, () =>
      ++calls === 1 ? new HttpResponse(null, { status: 503 }) : HttpResponse.json({ items: [summary()], next_cursor: null }),
    ));
    page();
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("link", { name: summary().name })).toBeInTheDocument();
  });

  test("a failure search that found nothing yet goes on to older traces", async () => {
    const queries = traces([], [summary()]);
    page("/traces?failure=WRONG_ANSWER");
    expect(await screen.findByText("No matching traces among the most recent ones.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Search older traces" }));
    expect(await screen.findByRole("link", { name: summary().name })).toBeInTheDocument();
    expect(queries.map((q) => [q.get("failure"), q.get("cursor")])).toEqual([["WRONG_ANSWER", null], ["WRONG_ANSWER", "1"]]);
  });

  test("filters go into the address and the request; days cover whole local days", async () => {
    const queries = traces([summary()]);
    page();
    const form = await screen.findByRole("form", { name: "Filter traces" });
    await userEvent.selectOptions(within(form).getByLabelText("Failure"), "WRONG_ANSWER");
    await userEvent.selectOptions(within(form).getByLabelText("Model call"), "rag.answer");
    await userEvent.type(within(form).getByLabelText("From"), "2026-12-01");
    await userEvent.type(within(form).getByLabelText("To"), "2026-12-28");
    expect(screen.getByRole("status", { name: "Address" })).toHaveTextContent(
      "/traces?failure=WRONG_ANSWER&purpose=rag.answer&from=2026-12-01&to=2026-12-28",
    );
    await screen.findByRole("table");
    const last = queries.at(-1);
    expect(last?.get("failure")).toBe("WRONG_ANSWER");
    expect(last?.get("purpose")).toBe("rag.answer");
    expect(last?.get("since")).toBe(new Date(2026, 11, 1).toISOString());
    expect(last?.get("until")).toBe(new Date(2026, 11, 29).toISOString());
    expect(screen.getByRole("link", { name: summary().name })).toHaveAttribute(
      "href",
      `/traces/${ID}?failure=WRONG_ANSWER&purpose=rag.answer&from=2026-12-01&to=2026-12-28`,
    );
  });

  test("a filter value the API would refuse is ignored", async () => {
    const queries = traces([summary()]);
    page("/traces?failure=NOPE&purpose=x&from=yesterday");
    await screen.findByRole("table");
    expect([...(queries[0]?.keys() ?? [])]).toEqual([]);
  });
});

describe("one trace", () => {
  test("loading, then the summary, the waterfall and the first failure opened", async () => {
    server.use(http.get(`${BASE}/v1/traces/:id`, async () => {
      await delay(50);
      return HttpResponse.json(TRACE);
    }));
    page(`/traces/${ID}`);
    expect(screen.getByText("Loading the trace…")).toHaveAttribute("role", "status");
    const article = await screen.findByRole("article", { name: TRACE.name });
    expect(article).toHaveTextContent("Look first at chat.turn: it is where WRONG_ANSWER happened first.");
    const waterfall = within(article).getByRole("table", { name: "Spans in call order, with their timing" });
    const rows = within(waterfall).getAllByRole("row").slice(1);
    // Tree order: each child after its parent, siblings by start.
    expect(rows.map((r) => within(r).getByRole("rowheader").getAttribute("data-depth"))).toEqual(["0", "1", "2", "2"]);
    expect(rows.map((r) => within(r).getByRole("button").textContent)).toEqual([TRACE.name, "chat.turn", "rag.rerank", "llm.complete"]);
    const [root, turn, , call] = [0, 1, 2, 3].map((i) => nth(rows, i));
    expect(turn).toHaveTextContent("First failure");
    expect(turn).toHaveClass("first-failure");
    expect(rows.filter((r) => r.textContent.includes("First failure"))).toHaveLength(1);
    expect(call).toHaveTextContent("120 in, 30 out");
    expect(call).toHaveTextContent("$0.0015");
    // Bars in a 1000-wide space over the trace's 1000 ms; a short span still shows.
    const bar = (row: HTMLElement | undefined) => row?.querySelector("rect");
    expect([bar(turn)?.getAttribute("x"), bar(turn)?.getAttribute("width")]).toEqual(["20", "900"]);
    expect(bar(turn)).toHaveClass("bar-failed");
    expect(bar(root)?.getAttribute("width")).toBe("30");
    // The first failing span's details are open.
    const detail = within(article).getByRole("region", { name: "chat.turn" });
    expect(within(detail).getByRole("row", { name: "app.retrieval.candidates 12" })).toBeInTheDocument();
    expect(within(nth(rows, 1)).getByRole("button")).toHaveAttribute("aria-pressed", "true");
  });

  test("another span's details on request", async () => {
    trace();
    page(`/traces/${ID}`);
    await userEvent.click(await screen.findByRole("button", { name: "rag.rerank" }));
    const detail = screen.getByRole("region", { name: "rag.rerank" });
    expect(detail).toHaveTextContent("candidates.cut after 10 ms: kept=5");
    expect(detail).toHaveTextContent("No attributes stored.");
  });

  test("a trace without failures has nothing to promote", async () => {
    trace({ ...TRACE, failures: [], first_failure: null, spans: SPANS.map((s) => ({ ...s, failures: [] })) });
    page(`/traces/${ID}`);
    expect(await screen.findByText("Choose a span to see its details.")).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Promote to test case" })).toBeNull();
  });

  test("a trace that is gone says so and links back with the filters", async () => {
    server.use(http.get(`${BASE}/v1/traces/:id`, () =>
      HttpResponse.json({ type: "", title: "Not found", status: 404, detail: "trace not found", code: "not_found", trace_id: null }, { status: 404 }),
    ));
    page(`/traces/${ID}?failure=WRONG_ANSWER`);
    expect(await screen.findByRole("alert")).toHaveTextContent("no longer stored");
    expect(screen.getByRole("link", { name: "All traces" })).toHaveAttribute("href", "/traces?failure=WRONG_ANSWER");
  });

  test("error, then a retry that works", async () => {
    let calls = 0;
    server.use(http.get(`${BASE}/v1/traces/:id`, () =>
      ++calls === 1 ? new HttpResponse(null, { status: 503 }) : HttpResponse.json(TRACE),
    ));
    page(`/traces/${ID}`);
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("article", { name: TRACE.name })).toBeInTheDocument();
  });

  test("treeOrder makes a span whose parent was not stored a root", () => {
    const orphan = span(9, "job.run", 7, 5, 1);
    expect(treeOrder([span(2, "chat.turn", 1, 20, 900), orphan]).map((s) => [s.span.name, s.depth])).toEqual([["job.run", 0], ["chat.turn", 0]]);
  });
});

describe("promote to test case", () => {
  const candidate: Candidate = {
    id: "c-1",
    trace_id: ID,
    failure: "WRONG_ANSWER",
    question: "When must meal receipts be submitted?",
    passages: [],
    note: "cited the wrong rule",
    created_at: "2026-12-28T10:05:00Z",
  };

  function promote(status: number) {
    const bodies: unknown[] = [];
    server.use(http.post(`${BASE}/v1/traces/:id/promote`, async ({ request }) => {
      bodies.push(await request.json());
      return HttpResponse.json(candidate, { status });
    }));
    return bodies;
  }

  test("a new candidate, once", async () => {
    trace();
    const bodies = promote(201);
    page(`/traces/${ID}`);
    const form = await screen.findByRole("form", { name: "Promote to test case" });
    expect(within(form).queryByLabelText("Failure")).toBeNull(); // one failure: nothing to choose
    await userEvent.type(within(form).getByLabelText(/Note for the reviewer/), "  cited the wrong rule ");
    await userEvent.click(within(form).getByRole("button", { name: "Promote to test case" }));
    expect(await within(form).findByText("Promoted as a candidate test case (WRONG_ANSWER).")).toBeInTheDocument();
    expect(within(form).getByRole("button", { name: "Promote to test case" })).toBeDisabled();
    expect(bodies).toEqual([{ failure: "WRONG_ANSWER", note: "cited the wrong rule" }]);
  });

  test("a trace promoted before keeps its candidate", async () => {
    trace();
    promote(200);
    page(`/traces/${ID}`);
    const form = await screen.findByRole("form", { name: "Promote to test case" });
    await userEvent.click(within(form).getByRole("button", { name: "Promote to test case" }));
    expect(await within(form).findByText("This trace was promoted before; that candidate is unchanged.")).toBeInTheDocument();
  });

  test("with several failures one is chosen; a refusal is explained", async () => {
    trace({
      ...TRACE,
      failures: [{ code: "RETRIEVAL_MISS", span_id: SPANS[2]?.span_id ?? "" }, { code: "WRONG_ANSWER", span_id: SPANS[1]?.span_id ?? "" }],
    });
    const bodies: unknown[] = [];
    server.use(http.post(`${BASE}/v1/traces/:id/promote`, async ({ request }) => {
      bodies.push(await request.json());
      return HttpResponse.json({ type: "", title: "Conflict", status: 409, detail: "the question is no longer stored", code: "conflict", trace_id: null }, { status: 409 });
    }));
    page(`/traces/${ID}`);
    const form = await screen.findByRole("form", { name: "Promote to test case" });
    await userEvent.selectOptions(within(form).getByLabelText("Failure"), "WRONG_ANSWER");
    await userEvent.click(within(form).getByRole("button", { name: "Promote to test case" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent("The question is no longer stored.");
    expect(bodies).toEqual([{ failure: "WRONG_ANSWER", note: "" }]);
  });

  test("hidden without the permission to promote", async () => {
    trace();
    page(`/traces/${ID}`, [...MEMBER, "traces:read"]);
    await screen.findByRole("article", { name: TRACE.name });
    expect(screen.queryByRole("form", { name: "Promote to test case" })).toBeNull();
  });
});
