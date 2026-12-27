# 0017: Spans are stored in PostgreSQL, per tenant, by an in-process writer

Status: accepted, 2026-12-27 (M4 slice 2). The store was the owner's choice when the M4 slices were drafted; the rest was decided in the build session. Say if it should change.

## Decision

Finished spans go to the tenant table `spans` (migration 0010), under the forced `tenant_isolation` policy like every tenant table.

- **One writer per process.** `core/traces.py` adds one span processor to the process's tracer provider. A finished span with a tenant becomes a row and waits in a bounded buffer (10,000 spans). A writer task drains the buffer every 2 seconds and at shutdown. It writes each tenant's rows in a transaction of that tenant, apart from every request. The API starts the writer in its lifespan and the worker in `serve()`.
- **Only spans with a tenant.** A span takes its local parent's tenant when it has none of its own. Health checks, anonymous and unauthenticated requests have no tenant, so they are not stored. A remote parent (a job's enqueuer) carries no attributes, so `job.run` sets the tenant itself.
- **An allowlist, not a denylist.** A row keeps only attributes named `app.*` or `gen_ai.*` (ours, all ids, counts, names and codes), plus the HTTP method, route template and status, and `error.type`. Strings are clipped to 200 characters, and events to 20 per span. The FastAPI request span's `http.url` (with the query string), `http.target`, `http.user_agent` and `net.peer.ip` are never stored. The table's size checks (8 KB per JSON column) make a mistake here fail loudly instead of filling the disk.
- **The span's own ids are the key.** The primary key is `(tenant_id, trace_id, span_id)`, not a UUIDv7: OpenTelemetry already makes the ids, and a span written twice is a no-op (`ON CONFLICT DO NOTHING`). `feedback` has a natural key in the same way.
- **Lossy on purpose.** A write that fails loses that batch. It is counted (`TraceWriter.failed`) and logged as a warning with the tenant id, the span count and the error type, never a message. A full buffer drops its oldest spans and counts them (`SpanBuffer.dropped`). Nothing is retried. Spans are diagnostics; a request never waits for, or fails because of, the trace store.
- **No per-message ASGI spans.** The FastAPI instrumentation is set up with `exclude_spans=["receive", "send"]`, so a streamed answer is one request span, not one span per event. They are excluded at the source rather than filtered in the store, so they cost nothing and the OTLP export (if configured) gets the same tree.
- **The API ignores incoming trace context.** The global propagator reads no `traceparent` from requests. The API is the edge: a client could otherwise put its requests into any trace it names, including another tenant's. Jobs keep continuing their enqueuer's trace through `jobs.traceparent`, which has its own propagator.
- **Retention: 7 days, daily.** The chart's CronJob `lotse-retention` runs `python -m lotse.core.traces prune` at 06:17 UTC, as `lotse_platform`. That role can only call `prune_spans(before)`, a `SECURITY DEFINER` function owned by `lotse_owner` (ADR 0002). Under forced RLS the owner needs read and delete policies on `spans`; it has those two and nothing more. `startingDeadlineSeconds` is one day, so a run missed while the demo was stopped happens when it starts again.

## Why

- **The tenant's own traces are tenant data.** A trace names documents, threads and prompt hashes, and shows what a tenant asked about and when. Row-level security keeps it as isolated as the messages it describes, with the same isolation tests. A separate trace backend would need its own tenant boundary.
- **One database to run.** The demo is one node (ADR 0004). A Collector and Tempo would be two more workloads with their own storage, for a single developer's portfolio.
- **The trace view (slice 4) is a query.** A trace is `SELECT … WHERE trace_id = …` under the tenant's session, joined to nothing.
- **Writes stay off the request path.** Batched inserts every 2 s are a few small transactions per second at demo load.

## Costs of this choice

- Spans finished in the last 2 seconds before a crash, or during a database outage, are lost.
- The table grows with traffic. At demo load this is small; seven days of a busy tenant would need partitioning by day, which this table can take later (expand-then-contract).
- A query across tenants (an operator looking for slow traces everywhere) needs a platform function. None exists yet.
- A client can no longer choose the `trace_id` of its request. To find its request in our traces it sends `X-Request-ID` (8 to 64 letters, digits, `-` or `_`), which the request span keeps as `app.request.id`.

## Alternatives

- **OpenTelemetry Collector and Grafana Tempo in the chart.** The standard stack, with a ready UI. Rejected by the owner for M4: more to run, and no tenant isolation without a proxy in front. OTLP export stays available (`LOTSE_OTLP_ENDPOINT`) for anyone who runs one.
- **A `BatchSpanProcessor` with a custom exporter.** It exports on its own thread. A synchronous database driver there would add a second connection pool, and `asyncpg` cannot be used from that thread. The writer task uses the app's pool on its own loop.
- **Writing spans in the request's transaction.** A failed request would lose its own spans (the ones that explain the failure), and the request would pay for the insert.
- **Filtering the ASGI spans in the store.** Possible, but they would still be created and exported.
- **A denylist of attributes.** A new instrumentation, or a new semantic-conventions version, could add a field with content and nobody would notice.
