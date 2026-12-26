import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, http, HttpResponse } from "msw";
import { describe, expect, test } from "vitest";

import type { Collection, DocumentRow } from "../../api/types";
import { BASE, renderWithTenant } from "../../test/renderWithTenant";
import { server } from "../../test/server";
import { pollInterval, POLL_MS } from "./hooks";
import { DocumentsPage } from "./index";

const HANDBOOK: Collection = { id: "c-1", name: "Handbook", visibility: "tenant", created_at: "2026-12-01T09:00:00Z" };
const BOARD: Collection = { id: "c-2", name: "Board minutes", visibility: "restricted", created_at: "2026-12-02T09:00:00Z" };
const STORE = "http://store.test/lotse-files/tenants/t-a/documents/d-9/v1?X-Amz-Signature=abc";

function doc(id: string, status: string, extra: Partial<DocumentRow> = {}): DocumentRow {
  return { id, collection_id: "c-1", title: `Doc ${id}`, status, current_version: status === "ready" ? 1 : 0, created_at: "2026-12-26T10:00:00Z", failure_reason: null, ...extra };
}

function collections(...items: Collection[]) {
  server.use(http.get(`${BASE}/v1/collections`, () => HttpResponse.json({ items, next_cursor: null })));
}

function documents(...pages: DocumentRow[][]) {
  server.use(
    http.get(`${BASE}/v1/collections/:id/documents`, ({ request }) => {
      const cursor = new URL(request.url).searchParams.get("cursor");
      const index = cursor ? Number(cursor) : 0;
      const items = pages[index] ?? [];
      return HttpResponse.json({ items, next_cursor: index + 1 < pages.length ? String(index + 1) : null });
    }),
  );
}

const page = () => renderWithTenant(<DocumentsPage />, { path: "/documents" });

describe("the collections list", () => {
  test("loading, then content: the first collection is opened", async () => {
    server.use(http.get(`${BASE}/v1/collections`, async () => {
      await delay(50);
      return HttpResponse.json({ items: [HANDBOOK, BOARD], next_cursor: null });
    }));
    documents([doc("d-1", "ready")]);
    page();
    expect(screen.getByRole("status")).toHaveTextContent("Loading collections…");
    const nav = await screen.findByRole("navigation", { name: "Collections" });
    expect(within(nav).getByRole("link", { name: "Handbook" })).toHaveAttribute("aria-current", "true");
    expect(within(nav).getByText("Restricted")).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Handbook" })).toBeInTheDocument();
  });

  test("empty: says how to start", async () => {
    collections();
    page();
    expect(await screen.findByText(/No collections yet/)).toBeInTheDocument();
  });

  test("error, then a retry that works", async () => {
    let calls = 0;
    server.use(http.get(`${BASE}/v1/collections`, () =>
      ++calls === 1 ? new HttpResponse(null, { status: 503 }) : HttpResponse.json({ items: [HANDBOOK], next_cursor: null }),
    ));
    documents([]);
    page();
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("heading", { name: "Handbook" })).toBeInTheDocument();
  });

  test("the collection in the address is opened", async () => {
    collections(HANDBOOK, BOARD);
    documents([]);
    renderWithTenant(<DocumentsPage />, { path: "/documents?collection=c-2" });
    expect(await screen.findByRole("heading", { name: "Board minutes" })).toBeInTheDocument();
  });

  test("a new collection is created and opened", async () => {
    const created: Collection = { id: "c-3", name: "Policies", visibility: "restricted", created_at: "2026-12-26T11:00:00Z" };
    let listed = [HANDBOOK];
    const bodies: unknown[] = [];
    server.use(
      http.get(`${BASE}/v1/collections`, () => HttpResponse.json({ items: listed, next_cursor: null })),
      http.post(`${BASE}/v1/collections`, async ({ request }) => {
        bodies.push(await request.json());
        listed = [HANDBOOK, created];
        return HttpResponse.json(created, { status: 201 });
      }),
    );
    documents([]);
    page();
    const form = await screen.findByRole("form", { name: "New collection" });
    await userEvent.type(within(form).getByLabelText("Name"), "  Policies ");
    await userEvent.selectOptions(within(form).getByLabelText("Who can see it"), "restricted");
    await userEvent.click(within(form).getByRole("button", { name: "Create collection" }));
    expect(await screen.findByRole("heading", { name: "Policies" })).toBeInTheDocument();
    expect(bodies).toEqual([{ name: "Policies", visibility: "restricted" }]);
  });

  test("a taken name is explained", async () => {
    collections(HANDBOOK);
    documents([]);
    server.use(http.post(`${BASE}/v1/collections`, () =>
      HttpResponse.json({ type: "", title: "Conflict", status: 409, detail: "a collection with this name already exists", code: "conflict", trace_id: null }, { status: 409 }),
    ));
    page();
    const form = await screen.findByRole("form", { name: "New collection" });
    await userEvent.type(within(form).getByLabelText("Name"), "Handbook");
    await userEvent.click(within(form).getByRole("button", { name: "Create collection" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent("A collection with this name already exists.");
  });
});

describe("the documents table", () => {
  test("loading, then content with each status", async () => {
    collections(HANDBOOK);
    server.use(http.get(`${BASE}/v1/collections/:id/documents`, async () => {
      await delay(50);
      return HttpResponse.json({
        items: [doc("d-1", "ready"), doc("d-2", "failed", { failure_reason: "The PDF is encrypted." }), doc("d-3", "pending")],
        next_cursor: null,
      });
    }));
    page();
    expect(await screen.findByText("Loading documents…")).toBeInTheDocument();
    const table = await screen.findByRole("table");
    const rows = within(table).getAllByRole("row").slice(1).map((r) => r.textContent);
    expect(rows[0]).toContain("Doc d-1");
    expect(rows[0]).toContain("Ready");
    expect(rows[1]).toContain("FailedThe PDF is encrypted.");
    expect(rows[2]).toContain("Waiting for upload");
  });

  test("empty", async () => {
    collections(HANDBOOK);
    documents([]);
    page();
    expect(await screen.findByText("No documents in this collection yet.")).toBeInTheDocument();
  });

  test("error, then a retry that works", async () => {
    collections(HANDBOOK);
    let calls = 0;
    server.use(http.get(`${BASE}/v1/collections/:id/documents`, () =>
      ++calls === 1 ? new HttpResponse(null, { status: 500 }) : HttpResponse.json({ items: [doc("d-1", "ready")], next_cursor: null }),
    ));
    page();
    expect(await screen.findByText("The documents could not be loaded.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Doc d-1")).toBeInTheDocument();
  });

  test("more pages are loaded on request", async () => {
    collections(HANDBOOK);
    documents([doc("d-2", "ready")], [doc("d-1", "ready")]);
    page();
    expect(await screen.findByText("Doc d-2")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Load more" }));
    expect(await screen.findByText("Doc d-1")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();
  });

  test("a document being processed is polled until it is ready", async () => {
    collections(HANDBOOK);
    let calls = 0;
    server.use(http.get(`${BASE}/v1/collections/:id/documents`, () =>
      HttpResponse.json({ items: [doc("d-1", ++calls < 2 ? "processing" : "ready")], next_cursor: null }),
    ));
    page();
    expect(await screen.findByText("Processing")).toBeInTheDocument();
    expect(screen.getByText("1 document is being processed.")).toBeInTheDocument();
    expect(await screen.findByText("Ready", {}, { timeout: POLL_MS * 2 })).toBeInTheDocument();
  });

  test("polling runs only while something is processing", () => {
    const pageOf = (...statuses: string[]) => ({ items: statuses.map((s, i) => doc(String(i), s)), next_cursor: null });
    expect(pollInterval([pageOf("ready"), pageOf("processing")])).toBe(POLL_MS);
    expect(pollInterval([pageOf("ready", "failed", "pending")])).toBe(false);
    expect(pollInterval(undefined)).toBe(false);
  });
});

describe("uploading", () => {
  const BODY = "# Leave\n\nStaff accrue two days of leave per month.\n";
  const SHA = "9K8c6HKuNZ1CK82KWUEy98z25ZqlEQ9OdtuCEIbXuUI="; // sha256 of BODY, base64 (computed with Python's hashlib)

  /** register, store and complete, in the order they arrive. */
  function uploadFlow({ upload = true, storeStatus = 200 } = {}) {
    const seen: { step: string; detail: unknown }[] = [];
    collections(HANDBOOK);
    documents([]);
    server.use(
      http.post(`${BASE}/v1/collections/c-1/documents`, async ({ request }) => {
        seen.push({ step: "register", detail: await request.json() });
        return HttpResponse.json(
          {
            document: doc("d-9", "pending", { title: "leave" }),
            upload: upload ? { url: STORE, method: "PUT", headers: { "Content-Type": "text/markdown", "x-amz-checksum-sha256": SHA }, expires_at: "2026-12-26T12:00:00Z" } : null,
          },
          { status: upload ? 201 : 200 },
        );
      }),
      http.put("http://store.test/*", async ({ request }) => {
        seen.push({
          step: "store",
          detail: {
            url: request.url,
            contentType: request.headers.get("Content-Type"),
            checksum: request.headers.get("x-amz-checksum-sha256"),
            authorization: request.headers.get("Authorization"),
            tenant: request.headers.get("X-Tenant"),
            body: await request.text(),
          },
        });
        return new HttpResponse(null, { status: storeStatus });
      }),
      http.post(`${BASE}/v1/documents/d-9/complete`, () => {
        seen.push({ step: "complete", detail: null });
        return HttpResponse.json(doc("d-9", "processing"), { status: 202 });
      }),
    );
    return seen;
  }

  const file = () => new File([BODY], "leave.md", { type: "" });

  test("hashes, registers, sends the file to the store with the signed headers, then completes", async () => {
    const seen = uploadFlow();
    page();
    await userEvent.upload(await screen.findByLabelText("Add files"), file());
    expect(await screen.findByText("leave.md: Uploaded")).toBeInTheDocument();
    expect(seen.map((s) => s.step)).toEqual(["register", "store", "complete"]);
    expect(seen[0]?.detail).toEqual({ title: "leave", mime: "text/markdown", bytes: BODY.length, sha256: SHA });
    expect(seen[1]?.detail).toEqual({
      url: STORE,
      contentType: "text/markdown",
      checksum: SHA,
      authorization: null, // the store never sees the user's token
      tenant: null,
      body: BODY,
    });
  });

  test("a file the collection already has is not sent again", async () => {
    const seen = uploadFlow({ upload: false });
    page();
    await userEvent.upload(await screen.findByLabelText("Add files"), file());
    expect(await screen.findByText("leave.md: Already in this collection")).toBeInTheDocument();
    expect(seen.map((s) => s.step)).toEqual(["register"]);
  });

  test("a refused store upload is reported and not completed", async () => {
    const seen = uploadFlow({ storeStatus: 403 });
    page();
    await userEvent.upload(await screen.findByLabelText("Add files"), file());
    expect(await screen.findByText(/leave.md: Failed The file could not be stored \(HTTP 403\)/)).toBeInTheDocument();
    expect(seen.map((s) => s.step)).toEqual(["register", "store"]);
  });

  test("a file of the wrong type or size is refused before anything is sent", async () => {
    const seen = uploadFlow();
    page();
    const input = await screen.findByLabelText("Add files");
    const big = new File(["x"], "big.pdf", { type: "application/pdf" });
    Object.defineProperty(big, "size", { value: 26 * 1024 * 1024 });
    await userEvent.setup({ applyAccept: false }).upload(input, [new File(["<p>"], "page.html", { type: "text/html" }), big]);
    expect(await screen.findByText(/page.html: Failed Only PDF, Markdown and plain text/)).toBeInTheDocument();
    expect(await screen.findByText(/big.pdf: Failed Files can be at most 25 MB/)).toBeInTheDocument();
    expect(seen).toEqual([]);
  });

  test("the table shows the new document after the upload", async () => {
    uploadFlow();
    let listed: DocumentRow[] = [];
    server.use(
      http.get(`${BASE}/v1/collections/:id/documents`, () => HttpResponse.json({ items: listed, next_cursor: null })),
      http.post(`${BASE}/v1/documents/d-9/complete`, () => {
        listed = [doc("d-9", "processing", { title: "leave" })];
        return HttpResponse.json(listed[0], { status: 202 });
      }),
    );
    page();
    expect(await screen.findByText("No documents in this collection yet.")).toBeInTheDocument();
    await userEvent.upload(screen.getByLabelText("Add files"), file());
    expect(await screen.findByRole("cell", { name: "leave" })).toBeInTheDocument();
  });
});

describe("permissions", () => {
  test("a reader sees the documents but no upload or create controls", async () => {
    collections(HANDBOOK);
    documents([doc("d-1", "ready")]);
    renderWithTenant(<DocumentsPage />, { path: "/documents", permissions: ["documents:read"] });
    expect(await screen.findByText("Doc d-1")).toBeInTheDocument();
    expect(screen.queryByLabelText("Add files")).not.toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "New collection" })).not.toBeInTheDocument();
  });
});

test("every tenant request carries the tenant", async () => {
  const tenants: (string | null)[] = [];
  server.use(
    http.get(`${BASE}/v1/collections`, ({ request }) => {
      tenants.push(request.headers.get("X-Tenant"));
      return HttpResponse.json({ items: [HANDBOOK], next_cursor: null });
    }),
    http.get(`${BASE}/v1/collections/:id/documents`, ({ request }) => {
      tenants.push(request.headers.get("X-Tenant"));
      return HttpResponse.json({ items: [], next_cursor: null });
    }),
  );
  page();
  await waitFor(() => {
    expect(tenants).toEqual(["acme", "acme"]);
  });
});
