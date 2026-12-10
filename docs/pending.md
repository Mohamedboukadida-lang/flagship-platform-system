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
| No rate limiting, idempotency keys or audit log | Not part of the M0 slice list | M1 and M2 |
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
| 5 | Collections and upload API: `POST/GET /v1/collections`, `POST /v1/collections/{id}/documents` returns a presigned PUT, `POST /v1/documents/{id}/complete` checks size and SHA-256 and enqueues `ingest_document` | Integration: happy path; changed file gets 409; same hash is a no-op; another tenant's id is 404; `documents:write` required |
| 6 | Parse and chunk: PDF, Markdown, plain text into sections; `chunk.py` per the spec (token target 400, overlap 60, never across headings) | Unit tests with small fixtures, including an oversized paragraph and a heading-only section; type sniffing rejects a renamed file |
| 7 | Embeddings: a minimal `llm/client.py` with `embed()` against an OpenAI-compatible endpoint (Ollama locally), plus a fake for tests; import-linter contract that only `llm/` calls model endpoints | Unit tests with the fake; one integration test against Ollama marked optional |
| 8 | Ingest handler: download, parse, chunk, skip known `content_hash`, embed in batches, one transaction to swap versions and set `ready` | Integration: a document becomes `ready` with chunks; killing the worker mid-ingest and restarting finishes without duplicates (the exit gate) |
| 9 | Search check: a plain hybrid query (vector and full text) over `chunks` to prove "searchable"; the real retrieval module is M2 | A question about a fixture PDF returns its chunk first; a 50-page PDF is searchable within 60 s locally |
| 10 | Deploy pieces: worker Deployment in the chart, S3 bucket and pod access in Terraform, ADR 0006 (job table instead of a broker) | `helm lint`, `terraform validate` and `test`; ADR written |

Notes for later slices:

- Jobs: a new kind is registered in `HANDLERS` in `lotse/worker.py` with its timeout. Handlers raise `NonRetryable` for bad input (status `failed`, no alert). `dead` jobs need the alert from spec section 13 (M4). Done jobs are never deleted yet; add a cleanup when the table grows.
- Slice 5: restricted collections are not enforced by row-level security; `collection_grants` must be checked in the service and in the retrieval query. Every endpoint that reads a collection needs a test with a non-granted member.
- Slice 7: the embedding model is `nomic-embed-text`, 768 dimensions (ADR 0005). The model name in settings and the column size must change together.
- Slice 9: the local pgvector is 0.8.7, which has iterative index scans (`hnsw.iterative_scan`). The spec warns that an HNSW scan with a tenant filter can return too few rows for a small tenant; test that with two tenants of very different sizes.
- Slice 5: `complete` can use `ObjectStore.head` to compare the stored size and SHA-256 with the registered ones; no download in the API.
- Slice 10: the worker Deployment uses the API image with `python -m lotse.worker --log-config backend/logging.json`. Its `terminationGracePeriodSeconds` must exceed the longest handler timeout, or a rollout cuts jobs off (they then rerun after the 5-minute lease). It serves no HTTP, so no HTTP probes.
- Slice 10: create the files bucket with the name Terraform already computes (`<name>-files-<account>`), give the API and worker pods access to it, and add the object store to `/readyz`.

Cut order if time runs short: MCP server, router, semantic cache, memory, forensics diff.

## Repo housekeeping (repository settings, owner only)

- Branch protection on `main` with the `ci` jobs required
- Secret scanning and push protection in Settings, Code security
