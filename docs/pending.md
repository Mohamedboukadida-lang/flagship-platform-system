# Pending

What is not done yet, in order. When an item lands on `main`, move it to `docs/progress.md`.

## To close M0

Exit gate: a logged-in request returns the caller's tenant on the public URL; the isolation suite runs in CI.

1. First deployment, by the owner, following `docs/runbooks/demo-deploy.md`: state bucket, `terraform apply`, fill the secret, GitHub variables and the `demo` environment.
2. Run `deploy/smoke.sh` against the public URL with `SMOKE_PASSWORD` set. That is the gate.
3. Commit the `.terraform.lock.hcl` files created by the first `terraform init`.

Expect step 2 to need fixes. These parts have never run: the node's first-boot script (k3s, Helm and cert-manager on Ubuntu 24.04), the release document, `deploy.yml`, the chart on a real cluster (hooks, probes, ingress, certificate).

## Known gaps in M0, on purpose

| Gap | Why | When |
| --- | --- | --- |
| No backups | The demo holds seed data only | M1, with the scheduler |
| Secret synced by the release script, not External Secrets Operator | One operator less on a small node | M8 or earlier |
| `lotse-cli` client allows the password grant | Needed for smoke tests and `curl` | Remove before real users |
| No rate limiting, idempotency keys or audit log | Not part of the M0 slice list. The upload endpoints are safe to repeat without keys (same file returns the same document, `complete` is a no-op once processing), but two concurrent first registrations of one file can still create two documents | M2 |
| CI has no image scan | Secret scan and dependency audit landed 2026-11-18; ECR scans images on push | M8 |
| GitHub Actions pinned by tag, not by commit SHA | The SHAs could not be looked up from the build sandbox; Dependabot now keeps the tags current | When Dependabot's first actions update lands |
| k3s channel and cert-manager chart not pinned to exact versions | Unknown until the first apply | After the first apply |
| No HTTP to HTTPS redirect; the only network policies keep pods from the instance metadata endpoint | Hardening | M8 |
| No worker traces | Spans need a tracer provider outside FastAPI | M4 at the latest |
| No embeddings endpoint on the demo | Ollama does not fit next to everything else on a t3.medium (owner decision 2026-12-20); uploads on the demo retry and then fail | A later slice: Ollama in the chart on a larger instance, or a hosted EU endpoint |
| API and worker pods share the instance role (ECR pull, the application secret) | Simplest way to reach S3 on one node (ADR 0008) | IRSA if more workloads arrive |

## M1: documents and ingestion (30 Nov to 13 Dec)

Spec section 8. Exit gate: a 50-page PDF becomes searchable; killing the worker mid-ingest loses nothing.

Draft slice list. Confirm or reorder before starting; each slice ends with its check passing in CI.

| # | Slice | Acceptance check |
| --- | --- | --- |
| ~~1~~ | ~~Object store~~ | Done 2026-11-25 (RustFS locally; see `docs/progress.md`) |
| ~~2~~ | ~~Schema: collections, grants, documents, versions, chunks~~ | Done 2026-12-04 (see `docs/progress.md`) |
| ~~3~~ | ~~Job queue~~ | Done 2026-12-10 (see `docs/progress.md`) |
| ~~4~~ | ~~Worker process~~ | Done 2026-12-10 (see `docs/progress.md`) |
| ~~5~~ | ~~Collections and upload API~~ | Done 2026-12-14 (see `docs/progress.md`) |
| ~~6~~ | ~~Parse and chunk~~ | Done 2026-12-14 (see `docs/progress.md`) |
| ~~7~~ | ~~Embeddings~~ | Done 2026-12-14 (see `docs/progress.md`); the Ollama test has not run yet |
| ~~8~~ | ~~Ingest handler~~ | Done 2026-12-15 (see `docs/progress.md`) |
| ~~9~~ | ~~Search check~~ | Done 2026-12-18 (see `docs/progress.md`); not yet run with real Ollama embeddings |
| ~~10~~ | ~~Deploy pieces~~ | Done 2026-12-20 (see `docs/progress.md`); never applied to AWS |

Notes for later slices:

- Jobs: a new kind is registered in `handlers_for` in `lotse/worker.py` with its timeout. Handlers raise `NonRetryable` for bad input (status `failed`, no alert). `dead` jobs need the alert from spec section 13 (M4). Done jobs are never deleted yet; add a cleanup when the table grows.
- Restricted collections (ADR 0006): every query that reads documents or chunks filters with `collection_access(...)`, including the slice 9 search check and the M2 retrieval query, and gets a test with a member who has no grant.
- Not built yet, though in the spec's endpoint table: `GET /v1/documents/{id}`, `DELETE /v1/documents/{id}`, and an endpoint to add or remove collection grants.
- Retrieval (slice 9, M2) must also require `ch.version = d.current_version`, not only `d.status = 'ready'` as in the spec's hybrid query: chunks of a version being ingested are committed batch by batch next to the current ones.
- A future endpoint that registers a new version must lock the document row (`FOR UPDATE`) and set it `processing` in the same transaction; `finish_ingest` relies on that to leave the document to the newest version's job.
- Not emitted yet: the `invalidate_cache` job (no cache before M7, and a kind without a handler would end `dead`) and the `document.ready` event (no event bus yet). Add both with their consumers.
- A document stays `processing` if its job dies without running its last attempt (a lease that expires on the last attempt makes the job `dead` in `claim_job`). The `dead` alert (M4) covers it; a sweep could mark such documents `failed`.
- Chunks carry no page number (the spec's table has none). Citations that open a PDF at the right page need it; decide in M2.
- Token counts are approximate (words and punctuation). Slice 7 may replace `count_tokens` with the model's tokenizer; `chunk_document` takes the counter as an argument.
- DOCX and HTML (spec section 8 file types) are not parsed yet; the API does not accept them either.
- Embedding model: `nomic-embed-text`, 768 dimensions (ADR 0005). `LOTSE_EMBED_MODEL` and the `chunks.embedding` column change together; `Embeddings` refuses vectors of any other size.
- The optional Ollama test (`backend/tests/integration/test_ollama.py`) has never run: the build session's network could not download the model. Run it once with Ollama on the host: `ollama pull nomic-embed-text`, then `LOTSE_TEST_OLLAMA_URL=http://localhost:11434/v1 uv run pytest backend/tests/integration/test_ollama.py`. Ollama is not in `compose.yaml` yet; slice 9's 50-page check needs it locally.
- pgvector: `compose.yaml`, CI and the chart use the floating tag `pgvector/pgvector:pg16`, which moved from pgvector 0.8.7 to 1.0.0 between two sessions. Search sets `hnsw.iterative_scan` itself, so it works on both, but pin the image (by digest) so local, CI and the demo run the same version.
- Search (slice 9) and M2 retrieval: an iterative scan stops after `hnsw.max_scan_tuples` (default 20,000) index tuples, so a member who may read only a small part of a very large tenant can still get fewer than k vector hits; the full-text side is exact. Measure in M2 before raising it. With a tenant filter alone the planner chose the btree index and an exact sort for a small tenant next to a large one, so no rows were lost there.
- M2 retrieval replaces `documents.service.search`; keep its isolation tests (`backend/tests/isolation/test_search.py`) for the new query.

- First apply (slice 10, unverified): run the runbook's metadata checks; check that DNS, Traefik and cert-manager still work with the `kube-system` and `cert-manager` policies; measure the worker's memory on a 50-page PDF against its 1 GiB limit (concurrency 2).
- The worker has no liveness probe: a hung worker stays up. Its leases expire, so jobs move to another worker, but with one replica nothing runs. Add a heartbeat file and an exec probe if it happens.
- The object store is not in `/readyz`, on purpose: the spec's readiness checks database and Redis, and an S3 hiccup should not take down endpoints that never touch files. Missing S3 access shows on upload instead; `deploy/smoke.sh` does not upload yet, so add an upload step.
- The console's direct browser uploads (M3) need a CORS rule on the files bucket.
- The Terraform lock files are still uncommitted: the build session installs the AWS provider from a local mirror of `releases.hashicorp.com` (the registry is blocked there), which records only one platform's hash.

Cut order if time runs short: MCP server, router, semantic cache, memory, forensics diff.

## M2: gateway, RAG and chat (planned 14 Dec to 17 Jan; starts in the buffer, since M1 ended a week late)

Spec sections 9, 10 and the streaming part of 7. Exit gate: golden set baseline and ablation table for four retrieval modes (keyword, vector, hybrid, hybrid with rerank). Cache, router and budgets are M7 (spec section 17); the gateway leaves room for them.

Draft slice list (2026-12-21). Confirm or reorder; each slice ends with its check passing in CI.

| # | Slice | Acceptance check |
| --- | --- | --- |
| ~~1~~ | ~~Chat schema~~ | Done 2026-12-21 (see `docs/progress.md`) |
| ~~2~~ | ~~Chat model client~~ | Done 2026-12-21 (see `docs/progress.md`); not yet run against a real chat model |
| ~~3~~ | ~~Gateway~~ | Done 2026-12-21 (see `docs/progress.md`, ADR 0009); not yet run against a real chat model |
| ~~4~~ | ~~Versioned prompts~~ | Done 2026-12-22 (see `docs/progress.md`) |
| ~~5~~ | ~~Retrieval: modes and query rewrite~~ | Done 2026-12-22 (see `docs/progress.md`). The search query stayed in `documents.service` instead of moving to `rag` (AGENTS.md: modules meet through `service.py`, never through each other's tables) |
| ~~6~~ | ~~Reranker on CPU, fused order when it fails; abstention threshold~~ | Done 2026-12-22 (see `docs/progress.md`, ADR 0010). Reranks 10 candidates in 2.5 s, not 30 in 250 ms as the spec says: out of reach on two vCPUs |
| ~~7~~ | ~~Answer: numbered sources, JSON generation, one repair retry, citation validation, abstention~~ | Done 2026-12-22 (see `docs/progress.md`); not yet run against a real chat model |
| ~~8~~ | ~~Chat API: threads, history with citations, SSE through a Redis stream with resumable event ids, `Idempotency-Key`, feedback~~ | Done 2026-12-24 (see `docs/progress.md`, ADR 0011); not yet run against real models |
| 9 | Golden set and evaluation: synthetic corpus, 80 questions per demo tenant, recall at 6, MRR, citation validity, faithfulness, abstention accuracy, injection resistance, cost, latency, for the four modes | The exit gate: baseline and ablation table in `evals/baselines/` |
| 10 | Deploy pieces: model endpoints and API key in the chart and the secret; ADRs (pgvector and full text in Postgres; validated JSON before display) | `helm lint`, render; ADRs written |

Owner decisions needed before the slice that uses them:

- Slice 9: the baseline needs real models. The build session cannot download Ollama models, so it runs on the owner's machine or against a hosted endpoint.

Notes:

- Threads are private to their user: services filter on `user_id` (another user's thread answers 404, like another tenant's), as collections do with `collection_access` (ADR 0006). RLS stays per tenant.
- Citations point at chunks without a foreign key: re-ingesting a document deletes the old version's chunks, and history must survive that. They also carry the document, version and collection, so history can re-check `collection_access` when it is read: a revoked grant must hide the source.
- `llm_calls` is insert-only for the application role, like the spec's audit log.
- The chat client has no streaming: answers are validated JSON before display (spec section 10). Add `stream` only if the line-based format becomes necessary.
- The chat client was never run against a real model. Once with Ollama: `ollama pull qwen2.5:3b`, then `LOTSE_TEST_OLLAMA_URL=http://localhost:11434/v1 LOTSE_TEST_OLLAMA_CHAT_MODEL=qwen2.5:3b uv run pytest backend/tests/integration/test_ollama.py`. Whether an endpoint enforces `response_format` with a JSON schema varies; slice 7 validates the text either way.
- Every tier runs on Ollama (ADR 0009), so a tier has no real fallback: all targets share one provider and one breaker. Add a second provider to a tier's list to get one.
- The gateway and embeddings are wired into the API (`core/resources.py`), not the worker, which calls no chat model yet. The gateway sets no span attributes yet; the ledger row carries the trace id.
- Nothing stops an edit to a published prompt file except review (AGENTS.md hazard). If it happens, consider a CI check that compares each `vN.md` with its hash on `main`.
- `rag/rewrite` v1 was written before slice 5 and never run against a model; slice 5 may replace it with v2 after its first tests.
- The worker loads no prompts yet: it calls no chat model. Load them in the worker when a job first does (M6 agents, or a rewrite job).
- Measure the query rewrite on Ollama and set `LOTSE_RAG_REWRITE_SECONDS` from it; 3 s is a guess.
- A rewrite that times out while its ledger row is being written loses that row (the call cost nothing on Ollama). If hosted models come back, write the row outside the timeout.
- A "turn" for the rewrite is one message, user or assistant, so 4 turns are two exchanges. The spec does not say; the golden set's follow-up questions (slice 9) will show whether 4 is enough.
- Slice 10: the reranker needs about 650 MiB in the API process (ADR 0010). Raise the chart's API memory limit from 512Mi to about 1.25Gi and set `LOTSE_RERANK_MODEL_DIR=/app/models/rerank`, or leave it unset and run without a reranker. Check the whole node still fits in 4 GiB.
- Measure the reranker on the demo node (a t3.medium) and set `LOTSE_RAG_RERANK_CANDIDATES` and `LOTSE_RAG_RERANK_SECONDS` from it; the defaults come from a 4-core build machine. Slice 9's ablation shows whether 10 candidates are worth it.
- `LOTSE_RAG_ABSTAIN_THRESHOLD` is unset: no abstention on a low score yet. Calibrate it on the golden set's unanswerable questions (slice 9); it is a logit, not a probability.
- A reranker batch that times out keeps its thread until it finishes, so the next request waits behind it. Under concurrent chat turns, consider cancelling between groups of `RUN_PAIRS`.
- `tokenizers` is held below 1.0 (1.0.0 of 2026-12-15 changed its API) and brings `huggingface-hub` along unused. Upgrade with a check of `enable_truncation`, `enable_padding` and `encode_batch`.
- The image uses the AVX2 model file. If the node has VNNI (most Cascade Lake and newer Xeons), `onnx/model_qint8_avx512_vnni.onnx` was 40 % faster here; Graviton needs `model_qint8_arm64.onnx`. Changing it is a manifest change (path and sha256).
- The local Hugging Face hosts (`huggingface.co`, `us.aws.cdn.hf.co`) are allowed in the build session's cloud environment `portfolio-projects`, which serves both repositories. CI on GitHub reaches them directly.
- The chat turn passes the rewritten query to the answer step, not the raw question, so a follow-up ("and for part-time staff?") keeps its context. The spec passes the raw question. The golden set's follow-up questions (slice 9) decide; passing both is the other option.
- The rewrite and the answer step escape their own delimiter tags. Spec section 14's shared wrapper (`guardrails/wrap.py`) should replace both by M8.
- The answer prompt was never run against a real model: `ollama pull qwen2.5:7b`, then `LOTSE_TEST_OLLAMA_URL=http://localhost:11434/v1 LOTSE_TEST_OLLAMA_CHAT_MODEL=qwen2.5:7b uv run pytest backend/tests/integration/test_ollama.py`. Whether Ollama enforces the schema (it has a `$defs` reference) is unverified; the reply is validated either way.
- Embeddings do not go through the gateway and write no ledger row. Spec section 9 lists an `embed` tier in the ledger; decide in M7 (budgets) whether embedding calls are accounted.
- Chat (slice 8), not done on purpose:
  - `done` carries no `usage`: cost per turn comes with budgets (M7). Spec section 7 lists it.
  - No `validating` status: validation happens inside the answer step, after the reply. `token` events are whole validated sentences, not model tokens (spec section 10: validated JSON before display).
  - No lock per thread: two messages sent at once on one thread both run, and each sees the history as it was when it started.
  - A thread's title is what the client sends (empty by default); nothing derives it from the first question.
  - The abstention reply is a fixed English sentence; `meta.abstained` gives the reason, for the console to say it in the user's language (M3).
  - The turn writes no spans of its own; the user and assistant messages carry the request's trace id. Spans per stage come with the tracing step.
  - Retrieval holds a database connection while it embeds the query (`rag.service.retrieve` takes a session). Split it if connections run short under load.
- Chat, consequences of ADR 0011: an API restart drops running turns, and their readers get `stream_lost`. The console (M3) must then resend with a new `Idempotency-Key`, since the old key replays the dead stream. Losing Redis forgets keys, so a retry makes a second turn.
- Answer text sits in Redis for 24 hours, in `chat:turn:*` streams. Erasure of a tenant or user (M8, spec section 14) must delete those streams too, or the lifetime must shrink.
- Check that the stream works through the cluster's ingress (slice 10): Traefik must not buffer `text/event-stream`, and its idle timeout must exceed `LOTSE_CHAT_KEEP_ALIVE_SECONDS` (15 s). The response sends `X-Accel-Buffering: no` and `Cache-Control: no-store`.
- The documents and tenancy routers use the session dependency's default scope, so they commit after the response is sent: a failed commit after 201 goes unnoticed by the client, and a request right after the response can miss the row. Use `Depends(tenant_session, scope="function")` there too, with a test like the chat API's failing-commit test (`docs/what-broke.md`, 2026-12-24).
- The database driver's own error message can still quote a value it could not encode (only a wrong type in our code causes it). If that ever matters, scrub exception text in `core/logging.py`.

## Repo housekeeping (repository settings, owner only)

- Branch protection on `main` with the `ci` jobs required
- Secret scanning and push protection in Settings, Code security
