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
| No files bucket in AWS yet (local RustFS only) | Nothing uploads yet | M1 slice 10 |
| No backups | The demo holds seed data only | M1, with the scheduler |
| Pods cannot use AWS credentials (metadata hop limit 1) | Nothing in a pod calls AWS yet | M1, for S3 |
| Secret synced by the release script, not External Secrets Operator | One operator less on a small node | M8 or earlier |
| `lotse-cli` client allows the password grant | Needed for smoke tests and `curl` | Remove before real users |
| No rate limiting, idempotency keys or audit log | Not part of the M0 slice list. The upload endpoints are safe to repeat without keys (same file returns the same document, `complete` is a no-op once processing), but two concurrent first registrations of one file can still create two documents | M2 |
| CI has no image scan | Secret scan and dependency audit landed 2026-11-18; ECR scans images on push | M8 |
| GitHub Actions pinned by tag, not by commit SHA | The SHAs could not be looked up from the build sandbox; Dependabot now keeps the tags current | When Dependabot's first actions update lands |
| k3s channel and cert-manager chart not pinned to exact versions | Unknown until the first apply | After the first apply |
| No HTTP to HTTPS redirect, no network policies | Hardening | M8 |
| Worker not deployed, no worker traces | Runs locally; the chart has no worker Deployment yet, and spans need a tracer provider outside FastAPI | M1 slice 10; tracing with M4 at the latest |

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
| 9 | Search check: a plain hybrid query (vector and full text) over `chunks` to prove "searchable"; the real retrieval module is M2 | A question about a fixture PDF returns its chunk first; a 50-page PDF is searchable within 60 s locally |
| 10 | Deploy pieces: worker Deployment in the chart, S3 bucket and pod access in Terraform, ADR 0007 (job table instead of a broker) | `helm lint`, `terraform validate` and `test`; ADR written |

Notes for later slices:

- Jobs: a new kind is registered in `handlers_for` in `lotse/worker.py` with its timeout. Handlers raise `NonRetryable` for bad input (status `failed`, no alert). `dead` jobs need the alert from spec section 13 (M4). Done jobs are never deleted yet; add a cleanup when the table grows.
- Restricted collections (ADR 0006): every query that reads documents or chunks filters with `collection_access(...)`, including the slice 9 search check and the M2 retrieval query, and gets a test with a member who has no grant.
- Not built yet, though in the spec's endpoint table: `GET /v1/documents/{id}`, `DELETE /v1/documents/{id}`, and an endpoint to add or remove collection grants.
- Retrieval (slice 9, M2) must also require `ch.version = d.current_version`, not only `d.status = 'ready'` as in the spec's hybrid query: chunks of a version being ingested are committed batch by batch next to the current ones.
- A future endpoint that registers a new version must lock the document row (`FOR UPDATE`) and set it `processing` in the same transaction; `finish_ingest` relies on that to leave the document to the newest version's job.
- Not emitted yet: the `invalidate_cache` job (no cache before M7, and a kind without a handler would end `dead`) and the `document.ready` event (no event bus yet). Add both with their consumers.
- A document stays `processing` if its job dies without running its last attempt (a lease that expires on the last attempt makes the job `dead` in `claim_job`). The `dead` alert (M4) covers it; a sweep could mark such documents `failed`.
- Slice 10: per running ingest job the worker holds the file (up to 25 MB) and the chunks in memory, and runs one parser process capped at 2 GiB of address space. Size the worker pod for `worker_concurrency` of those.
- Slice 10: the parser child is `python -m lotse.modules.ingestion.runner` with an empty environment, so the image must import `lotse` without any variable set. Check it in the image smoke test.
- Chunks carry no page number (the spec's table has none). Citations that open a PDF at the right page need it; decide in M2.
- Token counts are approximate (words and punctuation). Slice 7 may replace `count_tokens` with the model's tokenizer; `chunk_document` takes the counter as an argument.
- DOCX and HTML (spec section 8 file types) are not parsed yet; the API does not accept them either.
- Embedding model: `nomic-embed-text`, 768 dimensions (ADR 0005). `LOTSE_EMBED_MODEL` and the `chunks.embedding` column change together; `Embeddings` refuses vectors of any other size.
- The optional Ollama test (`backend/tests/integration/test_ollama.py`) has never run: the build session's network could not download the model. Run it once with Ollama on the host: `ollama pull nomic-embed-text`, then `LOTSE_TEST_OLLAMA_URL=http://localhost:11434/v1 uv run pytest backend/tests/integration/test_ollama.py`. Ollama is not in `compose.yaml` yet; slice 9's 50-page check needs it locally.
- Slice 10: the chart passes `LOTSE_EMBED_BASE_URL` (and the model) to the worker and the API; the demo node needs an Ollama with the model.
- Slice 9: the local pgvector is 0.8.7, which has iterative index scans (`hnsw.iterative_scan`). The spec warns that an HNSW scan with a tenant filter can return too few rows for a small tenant; test that with two tenants of very different sizes.
- Slice 10: the worker Deployment uses the API image with `python -m lotse.worker --log-config backend/logging.json`. Its `terminationGracePeriodSeconds` must exceed the longest handler timeout, or a rollout cuts jobs off (they then rerun after the 5-minute lease). It serves no HTTP, so no HTTP probes.
- Slice 10: create the files bucket with the name Terraform already computes (`<name>-files-<account>`), give the API and worker pods access to it, and add the object store to `/readyz`.

Cut order if time runs short: MCP server, router, semantic cache, memory, forensics diff.

## Repo housekeeping (repository settings, owner only)

- Branch protection on `main` with the `ci` jobs required
- Secret scanning and push protection in Settings, Code security
