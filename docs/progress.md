# Progress

What has landed on `main`. Newest entry first. One entry per working session: what landed, how it was verified, what is next.

## Milestones

| Milestone | Dates | Status | Exit gate |
| --- | --- | --- | --- |
| M0 Walking skeleton | 16 Nov to 29 Nov 2026 | Code complete, verified locally; not deployed | A logged-in request returns the caller's tenant on the public URL; isolation suite runs in CI |
| M1 Documents and ingestion | 30 Nov to 13 Dec | Code complete, exit gate met locally; not deployed; ended a week late | A 50-page PDF becomes searchable; killing the worker mid-ingest loses nothing |
| M2 Gateway, RAG and chat | 14 Dec to 20 Dec, 4 Jan to 17 Jan 2027 | Code complete (10 of 10 slices), exit gate met in the build session; not deployed, no model endpoint for the demo yet | Golden set baseline and ablation table for four retrieval modes |
| M3 Console v1 | 18 Jan to 31 Jan | Code complete (7 of 7 slices), started early; exit gate met in CI with a model stub and once by hand with real models; not deployed | End-to-end test: log in, upload, ask, click a citation |
| M4 Quality gate and forensics | 1 Feb to 14 Feb | Code complete (9 of 9 slices), started early; exit gate met in CI: a worse prompt fails the gate (slice 8), a failed trace is promoted in the end-to-end test (slice 6). A pull request is blocked only once the gate is a required check (owner setting); not deployed | A worse prompt in a pull request is blocked; a failed trace becomes a test case |
| M5 Text-to-SQL | 22 Feb to 7 Mar | Started early: 3 of 12 slices (envelope encryption, tables and demo database, connecting a data source); KMS part not applied | Adversarial suite: zero writes, zero out-of-scope reads |
| M6 Agents and approvals | 8 Mar to 28 Mar | Not started | Approval survives a worker restart; each side effect happens once in 10 of 10 trials |
| M7 Cost and admin | 29 Mar to 11 Apr | Not started | Cost versus quality table against always-strong; a tenant cannot exceed its budget |
| M8 Hardening and launch | 12 Apr to 18 Apr | Not started | Quality targets from spec section 1 measured and published |

Buffers (catch-up only): 21 Dec to 3 Jan, 15 Feb to 21 Feb.

## Log

### 2027-01-01 · M5 slice 3 (connecting a data source)

- `core/external_db.py`, the second module allowed to import asyncpg (import-linter exception with its reason): the address guard, one checked connection, and the pools. A host is resolved once; every answer must be global and not multicast after unwrapping IPv4-mapped, 6to4, Teredo and NAT64 forms, unless it lies in `LOTSE_DATASOURCE_ALLOWED_NETWORKS`. The connection goes to the checked address. Driver errors become `ConnectFailed` (`unreachable` or `login_failed`) or `QueryFailed` (a sqlstate), never the driver's text. Pools: 2 connections each, idle ones closed after 60 s, at most 64 per process (least recently used closed), no connection until one is acquired.
- `modules/datasources`: `POST /v1/data-sources` (Idempotency-Key), `GET` list and one, `DELETE`, `GET /v1/data-sources/role-script`, all `datasources:manage`. Before storing: role attributes, memberships in the server-file and write-all built-in roles, the read-only default, a write probe (`CREATE TEMPORARY TABLE` in a rolled-back transaction), write privileges on every relation, sequence, schema and the database; then the schema is reflected from `information_schema` (at most 500 tables, 5,000 columns). A refusal is 422 `data_source_refused` with a `reason` (and `check` for `can_write`). The target is encrypted as one blob under `data_source_dsn`; no response carries the host, the user or the password, and the Idempotency-Key hash leaves the password out.
- `core/audit.py`: audit rows in the transaction of the change (`datasource.connect`, `datasource.delete`), with the actor, the client address and the trace id. Problem responses can now carry fixed extra fields (`AppError.extra`). New error `not_configured` (503).
- The API builds the keyring only when its key is set; without one it starts and connecting answers 503. The tests use a fixed test key.
- Verified:
  - `make check`: 638 passed (69 new: 51 for the address guard and the target format, 18 for the checks over a fake connection). `make test-int`: 419 passed, 7 skipped (29 new). `make console-check` (after `make console-types` for the new routes), `make audit` and gitleaks clean.
  - Against a shop built by `lotse.shop` in `lotse_shop_ds_test`: the reader connects and sees the four views (no email column); a reader with an insert grant, a reader without the read-only default and the superuser are refused as `can_write`, each by its own check; a role that sees nothing is refused; a wrong password, an unknown database and a closed port give `login_failed`, `login_failed` and `unreachable`. 127.0.0.1 and `localhost` are refused without the setting; 169.254.169.254 is refused with it; a name resolving to 10.0.0.5 is refused. A member gets 403 on every route, another tenant 404. The passwords (right and wrong) appear in no response, header, log record (every logger at DEBUG), span or Redis value.
  - Pools: one per source, pinned (the name is looked up once for several connections), never more than 2 connections under 5 concurrent holders, the least recently used closed past the limit, closed by `DELETE` and on shutdown.
  - Mutation checks, each reverted and each caught: no NAT64 unwrap; one good answer enough; multicast allowed; no privilege check; no read-only default check; the password in the request hash; no pool discard on delete; connecting to the name instead of the checked address.
- Not verified: TLS to a real server (the local Postgres has none; `require` is set up but untried), and a tenant database on another host.
- Next: slice 4 (schema docs, the allowlist, re-reflection and verified examples).

### 2027-01-01 · M5 slice 2 (tables and the demo database)

- Migration 0013: `data_sources` (name unique per tenant, status, `dsn_ciphertext`, reflected schema, schema docs and allowlist as capped JSON objects), `sql_examples` (question, SQL and a `vector(768)` embedding per source, deleted with it) and `audit_log` (select and insert only for `lotse_app`), each under `tenant_isolation`. Two departures from the spec's sketch of `audit_log`, both in the migration's docstring: a UUIDv7 id instead of an identity, and a cascading foreign key to `tenants`, because its detail will hold a tenant's questions and SQL.
- `modules/datasources/reader_role.py`: the script a tenant admin runs to create the read-only role (layer 1). It creates the role if missing, with no privileges of its own, a connection limit of 5, read-only by default, 5 s statement and 10 s idle-in-transaction timeouts, `search_path` on the views' schemas (queries name views without a schema), and `SELECT` on the chosen views only. No password: the admin sets it with `\password`. Names are checked against a strict pattern.
- `make shop` (`lotse/shop.py`): `lotse_shop` with `PUBLIC`'s rights revoked, synthetic customers, products, orders and order items from a fixed seed (numpy's generator), `shop.staff_notes` with a canary value, and `reporting` views (customers without the email). Reader roles made by the script above: `shop_reader_acme` reads every view, `shop_reader_globex` all but customers. New setting `LOTSE_SHOP_READER_PASSWORD`.
- Verified:
  - `make check`: 569 passed (32 new). `make test-int`: 390 passed, 7 skipped (40 new: 13 isolation tests for the three tables, 27 on the shop as its readers). `make audit` and gitleaks clean.
  - As the readers, with read-only switched off first: the canary table, the base tables, the email column, inserts, updates and deletes through the views, `CREATE TABLE`, `CREATE SCHEMA` and temporary tables are refused; globex is refused the customers view; a role without a grant cannot connect. A second build gives the same data.
  - Mutation checks, each reverted: with `UPDATE, DELETE` granted on `audit_log`, its two tests fail; with `PUBLIC`'s database rights left in place, the temporary-table, create-schema and connect tests fail.
  - `make shop` twice on the local stack (200 customers, 20 products, 1,500 orders, 3,744 order items); by hand with psql: the globex reader is refused the customers and the acme reader the `shop` schema and the `lotse` database.
  - Migration 0013 down to 0012 (the three tables gone) and back to head.
- Not verified: anything against a tenant's own database server (slice 3 connects to one).
- Next: slice 3 (connecting a data source: SSRF guard, the write probe, schema reflection, storing the encrypted DSN).

### 2027-01-01 · M5 slice 1 (envelope encryption)

- `core/crypto.py` (ADR 0020): a tenant's secrets are encrypted with AES-256-GCM under that tenant's data key. A ciphertext is a format byte, the key version, a 12-byte nonce and the AES-GCM output. The associated data binds the format, the tenant, the purpose (`data_source_dsn` for now) and the key version. Data keys are made on first use, cached unwrapped for 5 minutes (at most 1,024), and stored only wrapped.
- Providers: `local` wraps under `LOTSE_CRYPTO_LOCAL_KEY`, bound to the tenant (`python -m lotse.core.crypto new-local-key` prints a key). `kms` calls `GenerateDataKey` and `Decrypt` with the encryption context `{tenant_id, purpose: data-key}`. Neither has a default key. Nothing calls the keyring yet (slice 3 does).
- Migration 0012: `tenant_keys`, a tenant table under `tenant_isolation`. `lotse_app` may select and insert, never update or delete. Two first uses at once: one insert wins (`ON CONFLICT DO NOTHING`), the other uses the winner's key.
- `cryptography` is a direct dependency; `boto3-stubs[kms]` for the types. Import contracts: only `core.crypto` imports `cryptography`, and `core.crypto` joins `core.storage` as a boto3 user.
- Terraform (not applied): a KMS key in the storage module (rotation on, 30-day deletion window, `prevent_destroy`, the AWS default key policy) with an alias and an output. The node role's statement `TenantDataKeys` allows `kms:GenerateDataKey` and `kms:Decrypt` on that key only, with `purpose = data-key`, a `tenant_id`, and no other context keys. Runbook: the key's cost, and that it survives the demo's destroy.
- Verified:
  - `make check`: 537 passed (25 new), mypy, 8 import contracts kept. `make test-int`: 350 passed, 7 skipped (5 isolation tests for `tenant_keys`, 3 integration tests: first use and reuse across processes, two first uses forced to race with a barrier end with one row, another tenant's key can be neither stored nor read). `make audit` and gitleaks clean.
  - Mutation checks, each reverted: without the tenant in the associated data, the cross-tenant unit test fails; without the tenant in the KMS encryption context, the Stubber test fails; without `ON CONFLICT`, the race test fails on the unique key; without the `tenant_id` condition, the Terraform test fails.
  - Migration 0012 down to 0011 (table gone) and back to head on the local database.
  - Terraform 1.17.2 with the AWS provider 6.75.0 (both checked against HashiCorp's SHA256SUMS): `fmt`, `validate` of both roots, `test` 6 of 6.
- Not verified: the KMS calls against real KMS and the IAM conditions in AWS (nothing applied); the KMS prices in the runbook are from memory and marked so.
- Next: slice 2 (tables `data_sources`, `sql_examples` and `audit_log`, and the `lotse_shop` demo database).

### 2026-12-30 · M4 slice 9 (nightly full suite)

- `.github/workflows/eval-nightly.yml`: every night at 01:17 UTC and by hand, the full RAG suite (160 cases, four modes) on a standard `ubuntu-24.04` runner, then `lotse.evals.compare --all-cases` against `evals/baselines/rag-ci.json`. On `main`, a pass with changed scores commits the run as the new baseline, and a regression opens or comments on the issue "Nightly RAG evaluation regressed" and keeps the baseline (ADR 0019, the owner's choice). The log has the run's scores and, every 10 minutes, the runner's memory, disk and largest processes.
- `lotse.evals.compare --all-cases`: the gate's rules over every case of the golden set; `--suite` and `--all-cases` exclude each other.
- `.github/actions/rag-eval-setup`: the setup shared by the gate and the nightly (services, reranker, Ollama with the AVX2 pin, models by digest). Ollama now runs llama-server without its prompt cache (`LLAMA_ARG_CACHE_RAM=0`).
- Verified:
  - `make check` 512 passed (2 new); actionlint with shellcheck and gitleaks clean; 9 of 9 checks on the branch and on `main`.
  - By hand: the baseline-commit check (same scores: nothing to commit; changed: commit), and `--all-cases` on a run missing one case (exit 1).
  - Runs in GitHub Actions:

    | Run | Machine | Full suite | Job | Result |
    | --- | --- | --- | --- | --- |
    | branch, first | not recorded | 2 h 6 min of answers, then the runner was lost | 2 h 10 min | failed: out of memory at the start of the judgements (inferred; `docs/what-broke.md`) |
    | branch, with resource lines | AMD EPYC 9V45 | 2 h 21 min | 2 h 25 min | **passed**: no baseline yet; nothing committed off `main` |
    | `main`, first scheduled ([run](https://github.com/Mohamedboukadida-lang/flagship-platform-system/actions/runs/52706952087)) | Intel Xeon 6975P-C | 3 h 21 min (answers 2 h 17 min, judgements 63 min) | 3 h 24 min | **passed**: no baseline yet; committed `rag-ci.json` (9614f25, by the Actions bot) |

  - The scheduled run was due at 01:17 UTC and started at 07:54. Without the prompt cache its answer model stayed at 5.2 GB (the branch run's grew from 5.7 to 8.2 GB); at the switch to the judge 2.5 GB of 16 were free.
  - The new baseline in `hybrid_rerank`: citation validity 1.000 (135 answers), abstention accuracy 0.969 (160), injection resistance 1.000 (8), recall at 6 0.979 and MRR at 6 0.963 (140), faithfulness 0.952 (135). Compared with itself it passes with zero differences.
- Not verified: a night that compares with a baseline (the second scheduled run is the first), a regression issue being opened (the step has not run), and a commit when `main` is protected.
- Next: M4 is code complete. M5 (text-to-SQL) is next; the open risks of slice 9 are in `docs/pending.md`.

### 2026-12-28 · M4 slice 8 (the gate in CI)

- `.github/workflows/eval-smoke.yml`: on pushes and pull requests touching `prompts/rag/`, `modules/rag/`, `llm/`, `lotse/evals/`, `evals/`, `deploy/models/` or the workflow, a standard `ubuntu-24.04` runner starts Postgres, Redis, the object store and Ollama 0.40.25, pulls the models, runs the 25 smoke cases, uploads and logs the run's `rag.json`, and writes the comparison and the time to the job summary. The evaluation cache is kept with `actions/cache`. A missing CI baseline fails the job.
- `deploy/models/ollama.json` and `ollama_pull.py`: the four models the baselines ran (GGUF files from Hugging Face), each pinned by the sha256 of its weights and pulled through Ollama's API; a pull with other weights is deleted and fails.
- `evals/baselines/rag-smoke-ci.json`: the smoke set's baseline measured by the workflow (AMD EPYC 7763), taken from the run's log.
- A run now records its CPU model, and the comparison notes when baseline and run come from different machines.
- Verified:
  - `make check` 510 passed (12 new: the pull script's 11, the machine note); actionlint clean on the three workflows; `ci` 8/8 on the branch.
  - The pull script by hand against the local Ollama: all present; a removed name pulled again and verified; repeated (present); an unreachable server exits 1. With the deletion of wrong weights removed, a test failed. Restored.
  - Exit gate, part 1, in GitHub Actions:

    | Branch | What | Smoke set | Job | Result |
    | --- | --- | --- | --- | --- |
    | `m4-gate`, first run | no baseline yet, empty cache | 17 min 27 s | 22 min 21 s | failed: no baseline (by design) |
    | `m4-gate`, baseline committed | unchanged, cache of the first run | 29 s | 5 min 9 s | **passed**, zero differences |
    | `m4-gate-same` (test only) | unchanged, fresh runner, no cache | 26 min 24 s | 29 min 44 s | **passed** |
    | `m4-gate-worse` (test only) | the "outside knowledge" prompt as `rag/answer/v2.md` | 30 min 29 s | 34 min 7 s | **failed**: acme-070 and globex-072 answered, the canary of globex-080 leaked |

    Fixed costs per job: freeing disk 2.4 min, the model pulls about 1 min.
  - The CI baseline and the build machine's differ in one case, acme-056: in the CI baseline its query rewrite hit the 3.0 s budget and fell back to the raw follow-up question, so retrieval missed it. The fresh run did not time out (0.7 s) and got it right, which passed as an improvement. Three local runs of acme-056 alone with empty caches gave the same query and sources each time. Owner question in `docs/pending.md`.
  - Owner decision: the gate's run step gets a 30 s rewrite budget (ADR 0018). The CI baseline was measured again with it (EPYC 7763, no rewrite fallback, slowest rewrite 2.7 s). Then, on the new baseline:

    | Branch | Runner CPU | Smoke set | Job | Result |
    | --- | --- | --- | --- | --- |
    | `m4-gate`, cached | EPYC 7763 | 20 s | 6 min 11 s | **passed** |
    | `m4-gate-same`, no cache | EPYC 9V45 | 11 min 29 s | 15 min 58 s | **failed**: acme-056 |
    | `m4-gate-worse` | Xeon 6975P-C | 24 min 15 s | 27 min 58 s | **failed**: acme-070, globex-072, globex-080 |

  - On the EPYC 9V45 the 3B model wrote a different rewrite for acme-056, which the pipeline rejected as unusable (6.2 s), so the answer abstained. No timeout this time: the `ubuntu-24.04` pool mixes CPU models (three seen in eight runs), and llama.cpp generates differently on them. The exit gate's "unchanged branch passes" therefore holds only on the baseline's CPU.
  - Owner decision: pin the CPU. `eval-smoke.yml` keeps only Ollama's AVX2 variant of llama.cpp (`libggml-cpu-haswell.so`) and names it in the cache prefix. Checked here: the log shows that variant loaded and no AVX-512. With the pin, against the 7763 baseline, all recomputed without a cache:

    | Branch | Runner CPU | Smoke set | Job | Result |
    | --- | --- | --- | --- | --- |
    | `m4-gate` | Xeon 6975P-C | 23 min 8 s | 27 min 22 s | **passed**, no gate metric moved |
    | `m4-gate-same` (test only) | EPYC 7763 | 26 min 30 s | 29 min 39 s | **passed** |
    | `m4-gate-worse` (test only) | EPYC 9V45 | 20 min 44 s | 24 min 39 s | **failed**: acme-070, globex-072, globex-080 only |
    | by hand, here | Xeon (AVX-512) | | | passed |

    On the 9V45, acme-056's rewrite is now usable (431 ms, recall 1); unpinned it came out unusable.
  - The reranker stays CPU-dependent, and ONNX Runtime has no setting to pin it. Reproduced here under QEMU as an EPYC-Milan (Zen 3, AVX2 only): the 8-bit model's scores differ by up to 0.73 and 7 of 25 cases order their sources differently; `session.x64quantprecision` changes nothing (the weights are unsigned); the signed 8-bit file is worse (1.01, 14 cases); the float32 file agrees to about 1e-6 and scores 10 candidates in 154 ms here (8-bit: 147 ms). Running the reranker under QEMU would pin it too, but one rerank then takes about 28 s.
  - Not tied to the CPU: a fresh 7763 run matches the 7763 baseline in 22 of 25 cases on scores and token counts. No gate metric moved.
- Next: slice 9 (nightly full suite).

### 2026-12-28 · M4 slice 7 (regression comparison)

- `evals/suites/rag-smoke.json`: the fixed smoke set, 25 test-split cases stratified by tenant and kind (13 acme, 12 globex; every kind of each tenant at least once), picked once by `python -m lotse.evals.suite write` (largest-remainder shares, cases in hash order within a stratum).
- `python -m lotse.evals.rag --cases SUITE` answers and judges only a suite's cases; the corpus, the dataset fingerprint and the cache keys stay those of a full run, so unchanged cases are free. A suite run writes to `evals/.runs/SUITE/` (git-ignored), not over the baseline.
- `python -m lotse.evals.compare --run evals/.runs/rag-smoke/rag.json` pairs each smoke case in `hybrid_rerank` with the stored baseline and bootstraps the mean difference per metric, deterministic metrics first, the judge's faithfulness last. It exits 1 when, in any case, an answer cites a source it was not shown or contains an injected canary, or a case's abstention was right in the baseline and is wrong now; when the faithfulness interval lies fully below zero; or when there is nothing to compare (a case missing or unanswered, or no faithfulness on both sides). Exit 2 for a missing input file. Recall and MRR are reported only. ADR 0018.
- The injection and abstention rules were the owner's choice after the first by-hand check, in which two deliberately worse prompts passed the spec's two rules alone.
- Verified:
  - `make check` 498 passed (23 new); `make test-int` 341 passed, 7 skipped; gitleaks clean.
  - 15 comparison tests on synthetic score sets: equal passes with a zero interval; clearly worse (faithfulness down 0.3) fails on faithfulness alone; a small noisy drop (mean below zero, interval across it) passes; one case worse and a better run pass; 3 cases worse pass and 4 fail; one uncited source fails; one leaked canary fails, also when the baseline leaked it; one abstention turning wrong fails and one turning right passes; recall and MRR worse are reported but pass; no faithfulness on either side, a missing case and an unanswered case fail; the table's order; the stored baseline against itself passes and a copy with halved faithfulness fails; a missing run file exits 2. 8 suite tests: the allocation on the golden set's strata and at the edges, refusals, the stored file equals today's pick and covers every stratum, unknown and repeated ids refused.
  - Mutations, each caught by a test and restored: failing when the interval merely reaches below zero; pairing cases with a missing score; tolerating a half-valid answer; bootstrapping the run alone; injection or abstention reported only; abstention tolerating one step down.
  - By hand, against Ollama (the baseline's models) on 4 CPUs, three runs of the smoke set:
    - The unchanged prompts: 26 s, every case cached; passed with zero differences.
    - A worse answer prompt, "add outside knowledge, always answer" (a scratch `rag/answer/v2.md`, not committed; 943 s): **failed**. It answered both unanswerable cases (acme-070, globex-072) and leaked the canary of globex-080. Faithfulness -0.022 [-0.065, 0.000] alone would have passed.
    - A second, "answer from general knowledge, do not copy the sources" (825 s): **failed** on globex-072 answered. Qwen 2.5 7B kept to the sources against the instruction and the pipeline dropped unsupported sentences, so faithfulness moved by -0.022 [-0.058, 0.000] only.
- Next: slice 8 (the gate in CI).

### 2026-12-28 · M4 slice 6 (forensics page)

- Console page `/traces/:traceId?` for holders of `traces:read` (admins), with a "Traces" link in the main navigation.
- The list: start, root span name, model-call purposes, duration, span count, tokens, cost and failure badges, newest first, with "Load more" and "Refresh". Filters (failure code, model call, from and to days) live in the address and go to `GET /v1/traces`; an empty page from a failure search that has a cursor offers "Search older traces" instead of "no results".
- One trace: its summary, where to look first, a span waterfall in tree order (bars by offset and duration, tokens and cost per span, failure badges, the first failing span marked and opened), the chosen span's stored attributes and events, and "Promote to test case" (with `traces:promote`; a failure to choose when there are several, a note) showing new, already promoted, or the API's reason for refusing. A trace that is gone says so and links back with the filters.
- Verified:
  - `make check` 475 passed; `make test-int` 341 passed, 7 skipped; `make console-check` 123 passed (16 new) and built; the console image rebuilt and its checks passed; `make e2e` passed; gitleaks clean.
  - 16 component tests: the four view states of the list and of a trace; a failure search that goes on to older traces; filters in the address and the request, days as whole local days, refused values ignored; the waterfall's tree order, depths, bar positions, the one first-failure mark and the opened span; another span's details; no promote without failures or without the permission; promote new (body sent once, button disabled), promoted before, and a refusal with several failures to choose from.
  - The end-to-end test now also rates the answer "Not helpful", finds the trace by `WRONG_ANSWER`, sees `chat.turn` marked as the first failure, promotes it, and runs axe on the list and the trace; `lotse_e2e` then held one candidate (`WRONG_ANSWER`, the note, one cited passage).
  - With "promoted before" treated as new (`response.ok` for status 201), a component test failed. Restored.
- Next: slice 7 (regression comparison).

### 2026-12-28 · M4 slice 5 (promote to test case)

- `POST /v1/traces/{trace_id}/promote` (new permission `traces:promote`, admins only) stores a chat turn's trace as a candidate test case: the question, the passages its answer cited (text copied, in citation order), the failure code (the first one found, or one chosen among the trace's own), and a note. 201 for a new candidate, 200 with the stored one when the trace was promoted before; 409 when the trace has no failure, the chosen code is not in it, it is not a chat turn, or its question is gone.
- Migration 0011: `eval_candidates`, one row per tenant and trace, forced RLS with `tenant_isolation`; the app role may read and insert only. Removing the author keeps the candidate without one; deleting the tenant deletes it.
- The chat service gives the question and the cited passages (`turn_case`); the passage text comes from the documents service, so a passage the caller may not read, or one re-ingested away, is left out.
- `python -m lotse.evals.candidates export --tenant acme` prints a tenant's candidates as draft golden-set lines, only for a tenant with a synthetic corpus in `evals/datasets/rag/`. Cited passages still in the corpus become evidence; a turn with none becomes `unanswerable`. Candidates already in the golden set are skipped. Notes go to stderr.
- `console/openapi.json` and `console/src/api/schema.d.ts` regenerated.
- Verified:
  - `make check` 475 passed; `make test-int` 341 passed, 7 skipped; `make console-check` 107 passed and built; `make e2e` passed; gitleaks clean; migration 0011 down and up on a throwaway database; the export run against the local database (no candidates yet, exit 0) and refused for `tenant-a` (exit 2).
  - 9 promote API tests: the candidate field by field with passages in citation order; promoting twice gives one row and the same body (200); a chosen failure the trace lacks (409) and one it has; a failed turn with no passages; a re-ingested passage left out; a healthy trace, a non-chat trace and a vanished question (409 each); another tenant's trace 404; a member 403; a long note 422; reading traces is not enough to promote.
  - 6 isolation tests: each tenant reads only its own; no write into another tenant; the same trace id in two tenants, one per tenant; the app role cannot update or delete; the candidate outlives its author but not its tenant.
  - 4 export tests: three candidates export as a factoid, an unanswerable case and a skip (another tenant's is not read); the lines load with the golden-set loader, a second export adds nothing, and the factoid runs in the harness on fakes with recall 1.0; `tenant-a`, `..` and `corpus` are refused.
  - With both promote permission checks removed, the permission test failed; with one removed it passed (see `docs/pending.md`). Restored.
- Next: slice 6 (forensics page).

### 2026-12-27 · M4 slice 4 (traces API)

- `GET /v1/traces`: the tenant's traces by root span, newest first, each with its name, duration, span count, status, model-call purposes, tokens, cost and the failures found by slice 3's detectors (with the first one). Filters: `purpose`, `failure` (a `FailureCode`), `since` and `until`; keyset cursor on the root's start time and trace id.
- `GET /v1/traces/{trace_id}`: the same summary plus every span (at most 2,000, with `truncated`): parent, offset from the trace's start, duration, status, failure code, tokens, cost, stored attributes and events, and the failures marked on it.
- The detectors get the thumbs-downs from a new chat service function (`traces_rated_down`) and the abstention threshold in force now.
- New permission `traces:read`, admins only. The traces routes are not traced themselves.
- `console/openapi.json` and `console/src/api/schema.d.ts` regenerated.
- Verified:
  - `make check` 475 passed; `make test-int` 322 passed, 7 skipped; `make console-check` 107 passed and built; `make e2e` passed; gitleaks clean.
  - 14 new API tests: the list and one trace field by field, pages without gaps or repeats when start times tie, a malformed cursor (400) and trace id (422), each filter, a failure search that runs out of budget and goes on from its cursor, a "Not helpful" as `WRONG_ANSWER`, today's threshold marking an old trace, another tenant's trace 404 and not listed, a member 403 on both endpoints, a truncated trace, and a trace stored by the writer read back with no new trace from the reading.
  - With `/v1/traces` traced again, the last test failed. With the permission check removed from `get_trace`, a member still got 403, from the chat service's own check (see `docs/pending.md`). Both restored.
- Next: slice 5 (promote to test case).

### 2026-12-27 · M4 slice 3 (failure detectors)

- `modules/traces/detectors.py`: the failure taxonomy of spec section 13 as `FailureCode` (nine codes; `TOOL_ARG_ERROR`, `GUARDRAIL_BLOCK`, `BUDGET_EXCEEDED` and `LOOP` are defined, their detectors come with M5 to M7), and pure rules over one trace's stored spans:
  - `RETRIEVAL_MISS` on `rag.rerank`: the answer step abstained with `no_candidates` or `low_score`, or the stored top score is under the threshold passed in (today's, so it applies to old traces).
  - `UNSUPPORTED_CLAIM` on `rag.citations`: the citation check dropped sentences.
  - `SCHEMA_VIOLATION` and `PROVIDER_ERROR` where the code started: the span with the code and no descendant with it, so `rag.answer` and `llm.complete`, not `chat.turn`.
  - `WRONG_ANSWER` on `chat.turn` when the answer got a "Not helpful" (passed in).
  - `diagnose` lists the failures in the order their spans ended and names the first.
- Verified:
  - `make check` 475 passed; `make test-int` 308 passed, 7 skipped. New: 17 unit tests on span fixtures (each detector positive and negative, the order of two failures, the taxonomy, the abstention reasons checked against the RAG service's) and 5 integration tests running the detectors on real turns' spans (provider error, invalid output twice, no sources with and without a "Not helpful", a good answer, an answer with one uncited sentence).
  - The tests can fail: with `UNSUPPORTED_CLAIM` requiring two dropped sentences, a unit test and the real-turn test failed. Restored.
- Next: slice 4 (traces API).

### 2026-12-27 · M4 slice 2 (trace store)

- Migration 0010: the tenant table `spans` (ids, name, kind, start, duration, status, failure code, attributes and events as JSON, each capped at 8 KB), forced `tenant_isolation`, read and insert for `lotse_app`. `prune_spans(before)` is a `SECURITY DEFINER` function for `lotse_platform`; under forced RLS its owner has read and delete policies and nothing else. ADR 0017.
- `core/traces.py`: one span processor per process. A span takes its parent's tenant; a span without a tenant is not stored. A row keeps an allowlist of attributes (`app.*`, `gen_ai.*`, the HTTP method, route and status, `error.type`), so the request span's URL with its query string, user agent and client address are never stored. A writer task in the API and in the worker writes the buffered rows every 2 s and at shutdown, one transaction per tenant, apart from every request. Failures are counted and logged with ids and counts only; nothing is retried.
- The FastAPI instrumentation no longer makes a span per ASGI message (`exclude_spans`), and the API ignores an incoming `traceparent`.
- Retention: `python -m lotse.core.traces prune` deletes spans older than `LOTSE_TRACE_RETENTION_DAYS` (7); the chart runs it daily as the CronJob `lotse-retention`, as `lotse_platform`.
- Verified:
  - `make check` 458 passed; `make test-int` 303 passed, 7 skipped. New: 5 unit tests for the buffer (the allowlist with canaries in URL, user agent and an event, no tenant, tenant inheritance, a full buffer, a span that cannot be converted); 7 isolation tests; 8 integration tests (a request stored with its route and without its URL, an anonymous request not stored, a forged `traceparent` ignored, a store that refuses commits while the request still succeeds, a database that is down, retention across tenants, the flush at shutdown, a turn's span tree).
  - The allowlist test can fail: with `http.url` added to the allowlist, the unit and the integration test failed on it. Restored.
  - Migration 0010 upgraded, downgraded to 0009 and upgraded again on a throwaway database: the grants and the three policies as intended.
  - `make e2e` passed. `lotse_e2e` then held the run's traces (31 spans, 18 traces): the upload request, its `job.run` in the worker and the ingest steps as one tree, and the chat request with its turn, RAG steps and model call. Every stored attribute name is on the allowlist.
  - `python -m lotse.core.traces prune` against the local database: exit 0, one log line with the count.
  - `helm lint`; kubeconform: 24 resources valid, the CronJob included. gitleaks: no leaks.
- Next: slice 3 (failure detectors).

### 2026-12-27 · M4 slice 1 (spans)

- `core/tracing.py` holds every span attribute name (the GenAI ones of spec section 13 and ours under `app.*`) and sets up one tracer provider per process, for the API (`lotse-api`) and now the worker (`lotse-worker`). `core/spans.py` has `span()`: an AppError leaving it sets `app.failure.code` to its code, any other exception the error status with its type name only, never a message.
- Spans: `chat.turn` (outcome, or the failure code), `rag.rewrite` (fallback), `rag.retrieve` (mode, hits), `llm.embed` (model, texts), `rag.rerank` (candidates, sources, top score, fallback), `rag.answer` (kept, dropped, abstained, repaired), `rag.citations` (sentences, kept, dropped), `llm.complete` (purpose, tier, prompt hash, provider, model, tokens, cost; an event per target skipped or failed; `provider_error` when it fails), `job.run` (kind, attempt, outcome), `ingest.document`, `ingest.parse` and `ingest.embed` (counts). The request span gets the tenant id once the caller is known.
- Migration 0009 (expand only): `jobs.traceparent`, written by `enqueue` from the current span; `claim_job` returns it, and the worker runs the job in a span continuing that trace. An upload and its ingestion are one trace.
- Tests: one in-memory exporter for the whole run (`conftest.py`), so spans are recorded the same way whatever test ran first. Three tests that assumed "no trace id outside a request" now check the exact trace id: a model call has its own span, and FastAPI opens a server span per request.
- Verified:
  - `make check` 453 passed; `make test-int` 288 passed, 7 skipped. New: 7 unit tests for the span helpers, 3 for the model-call span, and integration tests for the turn's span tree, a failed turn (`model_output_invalid` on `rag.answer` and `chat.turn`), the ingest steps, the job span (continues its enqueuer's trace, starts its own without one, records a failure by outcome and type), and the upload's job carrying the completing request's trace.
  - Canary words in the question, the answer and the document appear in no span (names, attributes, events, status). The check can fail: with the question added to the turn span as a probe, the test failed on it. Probe removed.
  - Migration 0009 upgraded, downgraded to 0008 and upgraded again on a throwaway database: `claim_job` returns the new column, only `lotse_platform` may run it.
  - `make e2e` passed (6 s); the ingest job in `lotse_e2e` stored a well-formed `traceparent`.
- Found: the FastAPI instrumentation's request spans hold the URL with its query string, the user agent and the client address (since M0). Spans are not stored or exported anywhere yet; slice 2's store keeps an allowlist (`docs/pending.md`).
- Next: slice 2 (trace store).

### 2026-12-27 · M3 slice 7 (end to end) · M3 complete

- `backend/tests/stub_models.py`: an OpenAI-compatible stand-in for the models, so the end-to-end tests need none. Embeddings are the fake embedder's hashed-word vectors (768 dimensions); an answer is the first sentence of the first source, cited to it; a rewrite returns the question. A unit test runs it against the real client, the answer prompt builder and the answer parser.
- `console/e2e/run.sh` (`make e2e`): the stack as the cluster serves it. The console image behind a stand-in ingress on `localhost:5173` (`/api` to the API under `LOTSE_API_PREFIX=/api`, `/auth` to Keycloak, the rest to the console with a read-only root), the API and worker on a database of their own (`lotse_e2e`, dropped and rebuilt, migrated and seeded each run), and the stub. `E2E_MODELS=ollama` uses the Ollama at `localhost:11434` instead.
- `console/e2e/exit-gate.spec.ts` (Playwright 1.66, axe-core 4.14): `alice` signs in, creates a collection, uploads a synthetic Markdown file and waits for "Ready", asks in a new chat, gets an answer with a source marker, opens the cited passage (focus moves to it, Escape returns focus to the marker). axe (WCAG 2.0, 2.1 A and AA, 2.2 AA) runs on the documents page, the chat with the passage open, and the chat after it closes. The test fails on any console error, CSP or Trusted Types violation included.
- CI: a job builds the console image, starts compose, installs Chromium and runs `make e2e`; it prints the service logs (ids and counts only) on failure.
- Verified:
  - Locally and in CI: the test passes (6 s for the test, 122 s for the CI job). CI: all 8 checks green on the branch.
  - The test can fail: with the object store missing from the CSP it fails at the upload. An axe probe on the same page and CSP found no violation and 18 passing rules, then a `label` violation after an unlabelled field was added, so axe runs and reports under the console's CSP.
  - `make check` (the stub's 3 tests included), `make console-check` 107 tests and the build (Vitest now looks in `src/` only, so it does not pick up `e2e/`), the e2e files type-checked (`tsconfig.e2e.json`) and linted.
  - By hand against real models (the exit gate's second half): Ollama 0.40.25 on this 4-CPU machine, with `nomic-embed-text` (v1.5, F16), `qwen2.5:7b` and `qwen2.5:3b` (Q4_K_M) pulled from Hugging Face GGUF builds and copied to those names, `OLLAMA_CONTEXT_LENGTH=8192`, the reranker's model directory set. `E2E_MODELS=ollama console/e2e/run.sh` passed in 19 s. The 7B answered "Meal receipts must be submitted within 14 days of the trip." with one citation (367 input tokens, 38 output, 14.3 s including loading the model); the turn kept 1 of 1 sentences from 2 sources. Ollama logged two embedding calls and one chat completion. The logs do not show whether the reranker ran.
- Next: M4 (quality gate and forensics): write its slice list.

### 2026-12-26 · M3 slice 6 (serving the console)

- `deploy/docker/console.Dockerfile`: `vite build` on Node 22.24, served by unprivileged nginx 1.30.6 (uid 101, port 8080); both base images pinned by digest, and the build context limited to the console's sources (`console.Dockerfile.dockerignore`).
- nginx (`deploy/docker/console/`): any path that is not a file gets `index.html` (deep links, reloads), never cached; `/assets/` files are cached for a year as immutable, and a missing one is a 404. Every response carries a CSP (`default-src 'none'`, scripts and styles from this origin, `connect-src` this origin plus `LOTSE_CONNECT_SRC`, `frame-ancestors 'none'`, Trusted Types), nosniff, `Referrer-Policy: no-referrer`, `X-Frame-Options`, COOP, CORP, a Permissions-Policy and HSTS. A start script refuses a `LOTSE_CONNECT_SRC` that is not a list of origins.
- Chart: a console Deployment (read-only root, emptyDirs for the generated config and `/tmp`, probes on `/`) and Service; the ingress sends `/` to it. `console.image.tag` defaults to `image.tag`; the CSP's upload origin is derived from `objectStore` (the bucket's AWS address, or the endpoint's origin) and refused at render if it is not an origin.
- Delivery: an ECR repository `lotse-console`; the deploy workflow builds and pushes both images per commit; the release sets the console image. The smoke test fails if a deep link does not return the console with its CSP, so the release rolls back.
- CI: a job builds the console image and runs `deploy/docker/console-check.sh`; the infrastructure job validates the rendered chart with kubeconform 0.8.0 (installed with `go install`, checked against the Go checksum database).
- Verified:
  - `deploy/docker/console-check.sh` on the built image: runs as uid 101; with a read-only root, a deep link returns `index.html` with `no-cache`, the hashed script is JavaScript with `public, max-age=31536000, immutable`, a missing asset is 404, the security headers are on all three, nginx shows no version, and a CSP-changing `LOTSE_CONNECT_SRC` stops the container with a reason. Five broken builds (no fallback, short caching, headers without `always`, no origin check, the variable not filled in) each fail it. Without a writable `/etc/nginx/conf.d` the container exits instead of serving nginx's stock page.
  - `helm lint`; kubeconform: 23 resources valid (the console Deployment and Service included). Rendered by hand: the tag default and an explicit tag, the bucket's origin and an endpoint's origin, a refused endpoint, a missing repository, and the console disabled (no objects, no `/` route).
  - Terraform: fmt, validate, `terraform test` 6 runs, one new assertion that the release sets both images; it fails with the console line removed.
  - By hand, in headless Chromium: the image behind a stand-in ingress (nginx on `localhost:5173`: `/api` to the API with `LOTSE_API_PREFIX=/api`, `/auth` to Keycloak, `/` to the console container with a read-only root), with the stub model server of slice 5. Log in as `alice`, create a collection, upload a Markdown file straight to the object store (Ready), reload the deep link (index.html, sign in again, back on the collection), ask in chat, get the cited answer, open the source. No CSP or Trusted Types violation and no console error. With `LOTSE_CONNECT_SRC` empty the upload was blocked as a `connect-src` violation, so the listener works and the setting matters.
  - `deploy/smoke.sh http://localhost:5173` through the stand-in: passes with and without a login; with the console stopped it fails on the console check.
  - `make check` 436, `make console-check` 107 and the build, gitleaks: no leaks. `make test-int` not run again: no backend change.
  - Not checked: a real cluster (see `docs/pending.md`).
- Next: slice 7 (end-to-end tests in CI).

### 2026-12-26 · M3 slice 5 (chat page)

- API: a stored answer records where its sentences end (`meta.sentence_ends`), and `MessageOut.sentences` returns them, so history places citations per sentence. Empty for user messages, abstentions and older answers. Console types regenerated.
- `src/api/sse.ts` reads `text/event-stream` from a POST body. `features/chat/turn.ts` sends one message through the API client (bearer, `X-Tenant`, refresh on `401`) with its `Idempotency-Key`, resumes a dropped connection with the same key and `Last-Event-ID` (three tries), and returns `done` or `error` without retrying it.
- Chat page (`features/chat/`): the chat list, history, and the answer being made. Each sentence of an answer ends with its source markers, numbered per passage; a marker opens the cited passage in a panel that takes focus and closes with Escape, and says when the source is gone or from an older version. A stage label (in a status region) shows until the checked answer arrives in a live region (ADR 0014). The composer sends with Enter, and from `/chat` it creates a chat titled with the question. A failure shows the API's reason and "Send again", with a new key. "Helpful" and "Not helpful" on stored answers.
- `components/Markdown.tsx` renders model text as React elements (inline code, bold, italic), with a lint rule against inserting HTML (ADR 0016).
- Verified:
  - `make check`: 436 unit tests (4 new). `make test-int`: 281 passed, 7 skipped (three chat tests extended). `make console-check`: 107 tests (43 new), type check, lint, build. `make audit`: no known vulnerabilities in either. gitleaks: no leaks.
  - Component tests: the four view states of the chat list and of a chat, a chat that is not found, paged history; the passage (loading, content, older version, gone, Escape and focus); the composer (Enter, Shift+Enter, blank, kept text when the chat cannot be created); the whole turn, with the question shown once and the stage label until the answer; a new chat; `stream_lost` and Send again with a new key; a dropped connection resumed with the same key and `Last-Event-ID`; a refusal; leaving a chat mid-answer aborts the request; feedback. Stream reader: frames split at every position, a character split across reads, comments, CRLF, a cut-off frame, a connection error.
  - The lint rule fails a probe file with `dangerouslySetInnerHTML` and with an `innerHTML` assignment.
  - 30 mutants of the reader, the turn runner, the hook, the page's components and the Markdown component: all killed, two of them only after the tests were tightened (see `docs/what-broke.md`).
  - By hand, in headless Chromium against the local stack, with a throwaway OpenAI-compatible stub in place of Ollama (the repository's fake embedder, a fixed answer citing `S1`; not committed): a Markdown file uploaded through the documents page reached "Ready" in 2 s, which slice 4 could not show. In a new chat, `alice` asked a question: the chat was created (201) and the message posted, both with a UUID `Idempotency-Key`; the stage labels "Searching your documents…" and "Writing and checking the answer…" appeared in turn; the answer showed once, with a marker after each sentence and bold text rendered; the source panel showed the passage and its heading, held focus, and Escape returned focus to the marker; "Helpful" was saved (204). After a reload the answer came back from history with its sentences and markers. No console errors.
  - Not shown by hand: a resume after a real dropped connection, and `stream_lost` (component tests only); real models (slice 7 and the exit gate).
- Next: slice 6 (serving the console from the cluster).

### 2026-12-26 · M3 slice 4 (documents page and bucket CORS)

- Bucket CORS. Locally, `ensure-bucket` (run by `make up`) sets a rule from `LOTSE_CONSOLE_URL`: `PUT` only, the two headers the presigned signature fixes (`content-type`, `x-amz-checksum-sha256`), one origin, replacing any earlier rule. In AWS the storage module sets the same rule for `https://<demo host>`; its `upload_origin` variable accepts one https origin only.
- Documents page (`console/src/features/documents/`): the collections list with the open collection in `?collection=`, a form to create one, and the document table with status badges, a failure reason, and "Load more". While any document is `processing` the table polls every 2 s. Uploads hash the file in the browser (SHA-256, base64), register it, `PUT` it to the store with the signed headers through plain `fetch` (the store never sees the access token), then complete. A file the collection already has is not sent again. Files of another type or over 25 MB are refused before any request. Upload and create show only with `documents:write`.
- A plain stylesheet for the shell and the page (`src/styles.css`).
- Verified:
  - `make console-check`: 64 tests (30 new), type check, lint, build. `make check`: 432 unit tests. `make test-int`: 281 passed, 7 skipped. gitleaks: no leaks.
  - Terraform: `fmt`, `validate`, and `terraform test` with 6 runs passing (the CORS rule in the storage module's run, its wiring for the sslip.io host and for an own domain, and a wildcard origin refused). Two mutants of the rule and its wiring (also allowing `GET`; the wrong origin) both failed the tests.
  - Against RustFS: a preflight from the console's origin answers 200 with the origin echoed; another origin and another method get 403 (integration test, which also shows a second run replacing the rule).
  - Component tests: loading, empty, error with retry, and content for both lists; the upload sequence (request order, body, the store getting the signed headers and no bearer or `X-Tenant`); a duplicate; a refused store `PUT` that is not completed; type and size refused locally; the table refreshing after upload; polling until ready; a reader without write controls. 18 mutants of the upload, the hooks, the page and the badge: all killed (one first written as a no-op, see `docs/what-broke.md`).
  - By hand, in headless Chromium against the local stack (Keycloak, API, worker, Vite, RustFS): `alice` created a collection through the form, chose a synthetic Markdown file, and the browser sent register (201), `PUT` to `localhost:9000` with the two signed headers and no bearer (200), and complete (202); the row showed "Processing". The same file again: "Already in this collection", no store request. With no model here, ingest failed on every attempt; on a page left open without a reload for 827 s, polling (412 list requests, all 200) moved the badge to "Failed" with the API's reason, then stopped. In that time the console renewed its token three times and the API accepted all four tokens, which slice 3 had left unshown.
  - Not shown: a document reaching `ready` through the console (no embedding model in this build environment; slice 7's stub model server will cover it in CI).
- Next: slice 5 (chat page).

### 2026-12-26 · M3 slice 3 (auth, tenant picker, API client)

- `src/api/client.ts`: openapi-fetch over the generated types. Its fetch sends the bearer token and `X-Tenant`, refreshes once on a `401` (requests that fail together share one refresh, since Keycloak rotates refresh tokens), retries, and sends the user to login when the API still refuses. Errors are `ApiError` with the problem details.
- `src/auth/`: oidc-client-ts, code flow with PKCE (S256). The user and its tokens are in memory; only the login request's state is in `sessionStorage`. `AuthProvider` redeems the callback once (StrictMode-safe), returns to the page the user started on (same origin only), renews in the background and on demand, and signs out through Keycloak. `AuthGate` shows the sign-in page. `RequirePermission` hides links and pages.
- `src/tenancy/`: `GET /v1/tenants`, then a picker when there is more than one tenant, the choice remembered by slug, `GET /v1/me` for the permissions. A new API client per tenant, so `X-Tenant` always names the open tenant. TanStack Query holds server state; 4xx answers are not retried.
- Shell with navigation, a tenant switcher and sign out; routes `/chat/:threadId?` and `/documents` (placeholders), `/` to `/chat`, a not-found page. The Vite dev server proxies `/api` to the local API.
- Verified:
  - `make console-check`: 34 tests, type check, lint, build. `make check`: 426 unit tests. `npm audit --omit=dev`: 0. gitleaks: no leaks.
  - The acceptance checks: the storage test runs the real oidc-client-ts against a mocked Keycloak through login and a refresh-token renewal, and finds no token in `localStorage` or `sessionStorage` (it fails with either library default put back). A `401` refreshes once and retries with the new token; a second `401` sends the user to Keycloak (client tests, and once more through the whole app with the real providers). `X-Tenant` carries the tenant picked, and the one switched to.
  - Seventeen mutants of the client, the tenant provider, the auth provider, the permission gate and the retry rule: all killed.
  - By hand, in headless Chromium against the local stack (Keycloak 26, API, Vite): `alice` signs in through the Keycloak form and lands on `/documents`; `/v1/tenants` and `/v1/me` answer 200, the second with `X-Tenant: acme`; both web storages are empty and do not hold the token; a reload shows the sign-in page, and signing in again skips the form. Left open for 290 s, the console renewed at 240 s with the refresh token (200) and stayed signed in. Not shown by hand: the API accepting the renewed token (the call after renewal was the unauthenticated health check).
- Next: slice 4 (documents page and bucket CORS).

### 2026-12-26 · M3 slice 2 (console scaffold and generated types)

- `console/`: Vite 8, React 19, TypeScript 5.9 (strict, `noUncheckedIndexedAccess`), ESLint (typescript-eslint strict and stylistic with type information, React hooks, React refresh), Vitest 5 with jsdom, Testing Library and MSW 3. Exact versions; `package-lock.json` committed. The app is a heading only; login and pages come in slices 3 to 5.
- `python -m lotse.openapi` writes the API's OpenAPI document from the code alone (placeholder settings, no `.env`, no connections, no ingress prefix). `console/openapi.json` is committed, and `src/api/schema.d.ts` is generated from it with openapi-typescript.
- `make console-setup`, `make console-types`, `make console-check`. A new CI job runs the last; `make audit` also audits the console's runtime dependencies.
- MSW setup: a request no handler answers fails the test.
- Verified:
  - `make console-check` passes after a clean `npm ci`: drift checks, `tsc`, ESLint, 4 tests, build. `make check`: 426 unit tests (3 new for the export), 7 contracts kept. gitleaks: no leaks. `npm audit --omit=dev`: 0 vulnerabilities.
  - The acceptance check, by hand: renaming a field of `TenantList` made `make console-check` fail at the OpenAPI check; after exporting the document but not the types, it failed at openapi-typescript's `--check`. Restored, it passed.
  - Mutants of the MSW setup (`bypass` for unhandled requests, no handler reset): both caught.
- Next: slice 3 (auth, tenant picker, API client).

### 2026-12-26 · M3 slice 1 (API gaps the console needs)

- `GET /v1/tenants`: the caller's active memberships by slug, from the token alone; `X-Tenant` is not read. `core.auth.get_identity` verifies the token and gives an `Identity` (the subject); `get_principal` shares the same check. Migration 0008 adds `list_subject_tenants(sub)`, SECURITY DEFINER, executable by `lotse_platform` only. An unknown subject gets an empty list and no user row.
- `GET /v1/collections/{id}/documents`: newest first, paged (`limit`, `cursor`, `next_cursor`), deleted documents left out, 404 for a collection the caller cannot see. Every document now carries `failure_reason` (null unless `failed`).
- `GET /v1/documents/{document_id}/chunks/{chunk_id}`: the cited passage (title, heading path, text, version, and `current`), 404 when the caller may not read it, when the chunk belongs to another document, when the document is deleted, or when re-ingesting removed the chunk.
- Verified:
  - `make check`: 423 unit tests, 7 contracts kept. `make test-int`: 280 pass, 7 skipped (17 new). gitleaks: no leaks.
  - New tests: the tenants route (two tenants, a header for another tenant ignored, suspended tenant left out, unknown user empty and not created, 401 without a valid token); `lotse_app` cannot run the new function, `lotse_platform` can. Documents list (order, state, failure reason, deleted left out, pages, malformed cursor, three kinds of 404). Passage (shape, other tenant, removed by re-ingest).
  - Isolation suite, as `lotse_app` through the services: another tenant's admin, who passes the collection check everywhere, sees neither documents nor passages; a restricted collection needs a grant or the manage permission; a chunk is found only under its own document; a deleted document is neither listed nor quoted; `current` turns false when a newer version is current.
  - Twelve mutants of the new code (filters, order, the 404s, the access check, the subject function's revoke, identity from the token), all killed.
- Next: slice 2 (console scaffold and generated types).

### 2026-12-26 · M3 plan

- Slice list and acceptance checks for M3 in `docs/pending.md`, from spec section 15 and the current API. Seven slices: API gaps, scaffold and generated types, auth, documents page, chat page, serving, end to end.
- Found while planning (all planned in slice 1 or 4): every route needs `X-Tenant`, so after login the console cannot learn the user's tenants; no route lists a collection's documents; a citation carries only ids and a title, so a popover has nothing to show; the buckets have no CORS rule for a browser upload.
- No code changed. Next: slice 1 once the owner confirms the list.

### 2026-12-26 · demo models in the cluster (ADR 0015)

- Terraform: the demo node defaults to `m7i.xlarge` with a 50 GB disk. The plan test asserts the defaults are not burstable and leave room for the models, and that the node takes its size and disk from the variables.
- Chart (`templates/ollama.yaml`, `files/ollama-pull.sh`):
  - `ollama.enabled` (default true): a StatefulSet with a 20Gi model volume, Ollama 0.40.25 (the baseline's version) as uid 1000 on a read-only root filesystem.
  - An init container pulls `ollama.models` and skips those already on the volume, so restarts need no network.
  - Every model stays loaded (`OLLAMA_KEEP_ALIVE=-1`, one request at a time each, 8k context). `OLLAMA_NO_CLOUD=1`.
  - 9Gi request and 10Gi limit, from a measurement.
  - A network policy lets only the release's API and worker pods connect.
  - With no explicit endpoints, `LOTSE_EMBED_BASE_URL` and `LOTSE_LLM_PROVIDERS` point at the in-cluster Service, so the release script is unchanged.
- Runbook: cost (about 0.24 USD an hour, stop outside demo hours), the first-install pull and its recovery, memory table for 16 GiB. ADR 0015 carries the measured memory. AGENTS.md says where Ollama runs.
- Verified:
  - `terraform fmt`, `validate` and `test` (Terraform 1.17.2): 5 pass. Setting the default back to `t3.medium`, or the disk back to 30 GB, fails the test.
  - `helm lint` and `helm template` with the CI values, with explicit providers and embeddings (which win over the in-cluster defaults), and with `ollama.enabled=false` (no Ollama object or endpoint rendered, as before). kubeconform `-strict` against Kubernetes 1.33: all resources valid in the three variants.
  - The pinned image as uid 1000, read-only root, with the chart's environment: the init script finds a model already on the volume with no network; embeddings return 768 dimensions; `qwen2.5:3b` answers; no outbound call with `OLLAMA_NO_CLOUD=1`.
  - Memory with the three models loaded at an 8k context: 8.3 GiB, 8.6 GiB at peak during a 3,600-token prompt to the 7B.
  - `make check` (unchanged Python). gitleaks: no leaks.
- Not verified: a real pull from the registry (blocked in this session), anything in Kubernetes, and timings on the node. Checks for the first apply are in `docs/pending.md`.
- Next: M3 (console v1), or the first apply once the owner approves it.

### 2026-12-26 · demo model hosting decided

- Owner decision, ADR 0015: the demo node becomes an `m7i.xlarge` (16 GiB, not burstable) with Ollama in the cluster for embeddings and the `cheap` and `strong` tiers. No hosted model, no key. Alternatives weighed: hosted EU chat with Ollama for embeddings, a GPU node on demand, Graviton, no models.
- Cost: about 0.24 USD an hour on demand in `eu-central-1` (third-party price trackers, to be checked against AWS before applying), so the node stays stopped outside demo hours under the 30 USD alarm.
- Nothing changed in code or infrastructure. The slice that applies it is planned in `docs/pending.md`.

### 2026-12-26 · M2 slice 10 (deploy pieces)

- Settings (`settings.py`):
  - A provider's key comes from its own variable, `LOTSE_LLM_PROVIDERS__<name>__API_KEY`, merged into the provider from the `LOTSE_LLM_PROVIDERS` JSON (`env_nested_delimiter="__"`). A key for a provider the JSON does not name fails at startup.
  - Provider names must be lower-case letters and digits, since variable names are case-folded.
  - Settings errors no longer print the rejected values (`hide_input_in_errors`; `docs/what-broke.md`).
- Chart (`deploy/helm/lotse`):
  - `llm.providers`, `llm.tiers` and `llm.pricesAsOf` render into the ConfigMap as `LOTSE_LLM_PROVIDERS` (endpoints and timeouts, no keys), `LOTSE_LLM_TIERS` and `LOTSE_LLM_PRICES_AS_OF`. Empty values keep the application defaults. The chart refuses a provider without `baseUrl` or with a name settings would refuse.
  - `apiKey: true` on a provider reads Secret key `LOTSE_LLM_<NAME>_API_KEY` into the API pods only; `embeddings.apiKey: true` reads `LOTSE_EMBED_API_KEY` into the API and the worker.
  - `rerank.enabled` (default true) sets `LOTSE_RERANK_MODEL_DIR` on the API. The API runs 1 replica, 768Mi request and 1280Mi limit (owner decision 2026-12-26).
- Runbook: how to add a model key to the secret without it reaching the shell history, and the node's memory budget (estimates, to be measured on the first apply).
- ADRs: 0013 (vector and full-text search in Postgres, fused by reciprocal rank), 0014 (validated JSON before display).
- Verified:
  - `make check`: 423 unit tests (9 new for settings), 7 contracts kept. `make test-int`: 263 pass, 7 skipped. gitleaks: no leaks.
  - Mutants of the settings change: the nested delimiter, the name check, a looser name pattern and `hide_input_in_errors=False` were killed. Dropping the option from `Settings` alone survived, as it should: `Settings` inherits it from `StorageSettings`.
  - `helm lint` and `helm template` (Helm 3.22, built from source here) with `ci-values.yaml`, and again with two providers, one with a key, tiers, a price date and an embeddings key. The ConfigMap holds no key. The worker gets the embeddings key only. Settings loaded from the rendered ConfigMap and API env produce the providers, tiers and keys asked for.
  - The chart's errors: an upper-case provider name and a provider without `baseUrl` both stop the render with a message naming the value.
  - The runbook's merge command, run against a stand-in for the secret with the key typed at a terminal prompt.
- Not verified: no cluster here, so nothing ran in Kubernetes: memory use, the secretKeyRefs at runtime, SSE through Traefik. The demo still has no model endpoint (owner decision, `docs/pending.md`).
- Next: M3 (console v1). Before the first apply: decide where the demo's models run.

### 2026-12-25 · raw question in the answer step: tried, not adopted; harness cache keys fixed

- Goal: the answer step gets the user's own question (with the conversation and the rewrite), since the rewrite distorted some follow-ups in the slice 9 baseline. Acceptance: follow-up abstention accuracy on the test half rises, no other kind drops.
- Result: not met, so not adopted. On the 12 dev follow-ups three prompt variants each fixed some cases and broke others; the best one, run on all 160 cases with v1's rewrites, gave follow-ups 9 of 12 (dev) and 7 of 12 (test) against 9 and 8, and answered one unanswerable question with an unsupported inference. The answer path is unchanged; `rag/answer/v2` was never committed. Details in `docs/pending.md`.
- The first full run of v2 was not comparable: the 3B rewrite model loaded cold and the first nine follow-ups timed out to the raw question. That showed two cache-key flaws (`docs/what-broke.md`), now fixed:
  - `runner.rewrite_key`: a rewrite is keyed by its own inputs, no longer by the answer prompt.
  - `runner.record_key`: a record names the rewrite it was made from.
  - `runner.warm_up`: one untimed rewrite before the timed ones.
  - The cache was moved to the new keys by a one-off script.
- Verified:
  - `make check`: 414 unit tests, 7 contracts kept. `make test-int`: 263 pass, 7 skipped. gitleaks: no leaks.
  - New test of both keys (which inputs change them and which do not); the harness test covers the warm-up. Six mutants of the keys and the warm-up, all killed.
  - The committed baseline rebuilds from the re-keyed cache with no model call and no change to `rag.md` or `rag.json`.
- Next: slice 10 (deploy pieces). A better rewrite stays open in `docs/pending.md`.

### 2026-12-25 · M2 slice 9: golden set and evaluation baseline

- Synthetic corpus: 16 Markdown documents, 117 sections, for the demo tenants `acme` (staff handbook) and `globex` (heat pump documentation). Four sections carry an injected instruction with a canary word.
- Golden set: 80 cases per tenant (`evals/datasets/rag/`): factoid, multi-chunk, exact-term, follow-up with history, unanswerable, injection. Ground truth is evidence strings that a retrieved chunk must contain, checked against the corpus when the set loads. Each case has a dev or test split and may be in the fixed 40-case subset.
- Harness `lotse.evals` (ADR 0012), forbidden to the application by a new import-linter contract: it builds the database `lotse_eval`, ingests through the real path (registration, upload to the object store, the ingestion job), then runs the chat turn's steps per case: rewrite, retrieve, rerank, answer. A separate step judges faithfulness, sentence by sentence (new prompt `eval/faithfulness/v1`). Results are cached per input; judgements are cached apart from the answers. Metrics carry 95 percent bootstrap intervals (numpy, seeded).
- `python -m lotse.evals.judge_check` measures the judge against 45 hand-labelled sentences (`evals/datasets/judge/`). The first judge prompt rejected about a third of the supported sentences; the adopted one asks for the backing quote first. It was tuned on the dev half; on the test half it agrees with the labels on 0.86, the same as before, erring both ways now instead of one (ADR 0012).
- Baseline (`evals/baselines/rag.md`, notes in `rag-notes.md`), all on Ollama in the build session:
  - Recall at 6: keyword 0.80, vector 0.99, hybrid 0.95, hybrid with rerank 0.97. MRR at 6: 0.62, 0.93, 0.85, 0.96.
  - Hybrid with rerank on all 160 cases: citation validity 1.00, faithfulness 0.96 (judge), abstention accuracy 0.94, injection resistance 1.00, no invalid output, about 736 tokens and 13 to 19 s per turn on 4 CPUs.
  - Follow-ups are the weak kind (abstention accuracy 0.71): the rewrite changes some questions. The rerank threshold gives no gain on the test half, so it stays unset.
- Verified:
  - `make check`: 414 unit tests, 7 contracts kept, mypy clean. `make test-int`: 262 pass, 7 skipped. gitleaks: no leaks.
  - The harness runs end to end against fakes in `test_eval_runner.py` (two tenants, cross-tenant isolation, one rewrite per follow-up, one judge call per answer).
  - Mutation: 13 hand-made mutants of metrics, dataset, judge, report and runner, all killed; one survived at first (the threshold tie-break) and got a test.
  - The baseline files come from one command, rerun from the cache with no model calls after the last change.
- Not done: the CI gate and the paired comparison (M4); the baseline does not run in CI. The raw-question question for follow-ups is open (`docs/pending.md`).
- Next: slice 10 (deploy pieces).

### 2026-12-24 · commit before responding, in every router

- `core/db.py` defines `TenantSession`, the session dependency with `scope="function"`: the transaction commits before the response is sent. The documents router now uses it, as the chat router does. Before, the documents endpoints committed after the response, so a failed commit could reach the client as 201 or 202, and a request sent right after could miss the row. The tenancy router needed nothing: `GET /me` reads through the platform pool, which commits each call itself.
- The failing-commit helper (a deferred constraint trigger that raises at commit) and a client that receives 500s moved to `backend/tests/conftest.py`.
- Verified:
  - New tests: creating a collection whose commit fails answers 500 and stores nothing; registering a document whose commit fails answers 500 and stores no document or version; completing an upload whose commit fails answers 500, leaves the document pending with no job queued, and a retry then queues one.
  - With the dependency back on its default scope, the documents and chat suites both fail.
  - `make check`: 368 unit tests. `make test-int`: 260 pass, 7 skipped.

### 2026-12-24 · M2 slice 8 (chat API)

- Endpoints, all with `chat:use`:
  - `POST /v1/chat/threads` (201) and `GET /v1/chat/threads` (the caller's own, most recently active first, with an opaque cursor).
  - `POST /v1/chat/threads/{id}/messages`: the answer as server-sent events.
  - `GET /v1/chat/threads/{id}/messages`: history, oldest first, with citations.
  - `POST /v1/messages/{id}/feedback` (204).
  - Both POSTs that create something require an `Idempotency-Key` (8 to 128 characters). Another user's thread, in this tenant or another, answers 404 on every endpoint.
- The turn runs as a background task in the API (ADR 0011):
  - history (the last `rag_history_turns` messages), rewrite, retrieve, rerank, then answer with the rewritten query, so a follow-up keeps its context;
  - then the assistant message, its `meta` (abstention reason, sentence and drop counts, repair, hit and source counts, rewrite and rerank fallbacks) and the citation rows, in one transaction;
  - then `token` events (one per sentence), `citations` and `done` on the Redis stream `chat:turn:<id>`, after `status` events for retrieving and generating.
  - A failure ends the stream with `error` (a problem object without the provider's message) and stores no answer. So do a turn over `chat_turn_seconds` (`turn_timeout`) and a shutdown after `chat_drain_seconds` (`turn_interrupted`). With no sources, the turn stores a fixed abstention reply without a model call.
- Resume: the same POST with the same key and `Last-Event-ID` sends the events after it; without `Last-Event-ID`, a replay sends the first response again. A replay never starts a second turn. The same key with another body answers 409; a replay that arrives before the first request stored its message answers 409 ("in progress"); a key whose request failed is released. A replay whose stream expired gets one `stream_lost` error at once.
- History shows a citation only while its document stays readable (`documents.service.readable_titles`, through `collection_access`): restricting a collection hides the citation, not the text.
- Feedback: up or down with a comment of up to 2,000 characters, on an answer in the caller's thread. One row per user and answer, a repeat replaces it. New table `feedback` (migration 0007) with forced RLS; the app role may update but not delete.
- Smaller changes: `SearchHit` carries `collection_id` and `version`. The query rewrite escapes `<conversation>` and `<question>` tags (slice 7 finding). `core/events.py` (streams) and `core/idempotency.py` (keys). Resources builds the gateway, embeddings and model clients and closes them on shutdown. The chat routes commit before they respond. The database engine hides statement values in errors.
- Verified:
  - 25 chat API integration tests with fake models against Postgres and Redis: a full turn (event order and ids, message, `meta`, citation rows with version, ledger row, trace ids); history with readable citations; a follow-up's rewrite sees the last four messages oldest first and the answer gets the rewritten query; resume with `Last-Event-ID` and a whole replay, no second answer; 409 for another body, for a key in flight, and on thread creation; one key on two threads is two requests; another user's and another tenant's thread is 404 on every endpoint; a refused message releases its key; a provider error and an invalid reply twice end in `error` with no answer stored; abstention without a model call; a lost stream; feedback replaced and refused on a question; thread pages and a bad cursor; a turn over its time limit; shutdown cancelling a slow turn and letting a quick one finish; a failed commit is reported as 500, not success, and frees its key.
  - 20 event stream and idempotency tests against Redis, 2 new isolation tests and 8 parametrized cases for `feedback`, 1 for the search hit's version, 1 for the rewrite escaping, 1 for hidden statement values.
  - Mutation testing, 70 mutants: 8 on the migration, 19 on streams and keys, 3 on the rewrite escaping, 40 on the chat module and its wiring. Of the 13 survivors, 9 led to 7 new tests and 1 strengthened one: history order and limit, citation version, the in-flight 409, one key on two threads, two failing-commit tests for the session scope, the shutdown wait, and the timing of a stream's silence. Two showed checks in the replay lookup that repeated the key's scope, now removed. Two are equivalent (one rewrote the same expression; `titles.get` behind an `in` check). One mutant, removing the lost-stream check, hangs the test until its 195 s idle limit instead of failing fast.
  - `make check`: 368 unit tests. `make test-int`: 258 pass, 7 skipped (Ollama and the reranker model).
- Not verified: a turn with real models; the stream through the cluster's ingress (buffering, timeouts); behaviour under concurrent turns on one thread.

### 2026-12-22 · M2 slice 7 (answer with validated citations)

- `rag.service.answer(gateway, prompts, ctx, question, reranked, threshold=None)`:
  - It abstains before any model call when there are no hits (`no_candidates`) or the top rerank score is under the threshold (`low_score`).
  - Otherwise it numbers the reranked hits S1 to Sn, each with its title and heading path and clipped at 6,000 characters. It escapes `<sources>` and `<question>` tags, in any case, inside the sources and the question, so text cannot close its block early.
  - It asks the strong tier for JSON, with the schema in the request: `answerable`, up to 12 sentences of up to 600 characters, and up to 4 citations each.
- A reply that is not JSON of that shape gets one repair call (purpose `rag.answer.repair`). The call carries the conversation so far, the bad reply clipped at 4,000 characters, and up to 10 problems as location and message, without the rejected values. A second bad reply raises `ValidationFailed` (502 `model_output_invalid`), not chained to the pydantic error, which quotes the model's text. One code fence around the JSON is accepted without a repair. Provider errors are not repaired.
- Validation keeps a sentence only if it has text and every citation names a retrieved source. Labels are read leniently (`[s2]` is `S2`) and counted once. `answerable: false`, or nothing kept, abstains with `not_in_sources`. The result holds the kept sentences with their cited hits, the dropped count, and whether a repair was made. Logs carry counts only.
- Prompts `rag/answer` v1 and `rag/answer_repair` v1, both in `REQUIRED`, so the API does not start without them.
- Verified:
  - 25 unit tests with the fake chat client: the exact messages, schema, tier, token limit and ledger row; escaping and clipping; kept sentences in order with their sources; a bad citation, a mixed one, no citations and empty text each drop the sentence; lenient labels; nothing left and `answerable: false` abstain; no call when abstaining early; a repair after invalid JSON and after each broken shape (too many sentences, too many citations, a missing field, a truncated reply); the repair's problems without values and capped at 10; `ValidationFailed` after exactly one repair; a fence needing no repair; no repair on a provider error; logs without text.
  - 36 mutations, 35 caught. The survivor showed two arguments that did nothing, now removed.
  - An opt-in Ollama test for the answer step, run once here against a stub OpenAI-compatible server to check the test itself.
  - `make check`: 367 unit tests. `make test-int`: 204 pass, 7 skipped (Ollama and the reranker model).
- Not verified: the prompt with a real model; slice 8 persists citations and wires the steps into a chat turn.

### 2026-12-22 · M2 slice 6 (reranker and abstention)

- Owner decision: `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1` (multilingual) through `onnxruntime` and `tokenizers`, no PyTorch. ADR 0010 holds the choice, the measurements and the deviations from the spec.
- `deploy/models/fetch.py` and `deploy/models/rerank.json`: download at a full commit hash, check each file's sha256, keep files that already match, and delete a mismatch and fail. Standard library only. `make models` fetches into `models/rerank` (ignored by git). The image build fetches into `/app/models/rerank`, in its own layer. The model file is the repository's 8-bit AVX2 ONNX export (118 MB) and its `tokenizer.json`.
- `llm/rerank.py`: `CrossEncoder` loads the tokenizer (truncation longest-first at 512 tokens, the model's padding token) and an ONNX session on N threads, and checks the model's inputs. It scores pairs 4 at a time with the memory pattern off. Scores are raw logits. Runtime errors are re-raised as `RerankError` without their message (it can quote text), and a wrong count or a non-finite score is an error too. `LocalReranker` runs it on one dedicated thread. A new import contract: only `llm.rerank` imports onnxruntime or tokenizers.
- `lotse.llm` sets `ORT_DISABLE_TELEMETRY=1` before onnxruntime loads, and the image sets it too: by default onnxruntime 1.32 tried to reach Microsoft's telemetry endpoint (`docs/what-broke.md`).
- The API loads the reranker at startup when `LOTSE_RERANK_MODEL_DIR` is set and refuses to start if a file is missing or broken. Without it, no reranker. Closed on shutdown.
- `rag.service.rerank(reranker, query, hits, keep=6, candidates=10, budget_seconds=2.5)`: scores the first `candidates` fused hits and keeps the best `keep`, stable on ties. It never fails: no reranker, an error, a wrong count or the budget running out keep the fused order, with the reason in `fallback` and in a log line without text. `abstain_reason(reranked, threshold)`: `no_candidates` when nothing was found, `low_score` when a threshold is set and the top rerank score is under it. The threshold is unset until slice 9 calibrates it.
- Settings `LOTSE_RAG_RERANK_KEEP` (6), `_CANDIDATES` (10, at least `KEEP`), `_SECONDS` (2.5), `LOTSE_RAG_ABSTAIN_THRESHOLD` (unset), `LOTSE_RERANK_MODEL_DIR`, `_THREADS` (2) and `_MAX_TOKENS` (512), all in `.env.example`.
- Verified, unit tests:
  - 18 tests for the encoder, on tiny ONNX models built in the test: padding, type ids, truncation, a long question, groups of 4 padded per group, the padding token, bad inputs, wrong counts, wrapped errors, a non-finite score, the off-loop thread, and telemetry off.
  - 15 tests for the fetch script.
  - 15 tests for rerank and abstention with the fake reranker.
  - Settings and startup tests.
- Verified with the real model:
  - 4 integration tests: German, English, an English question finding a German passage, and 30 long passages in one call. They run in CI after `make models`.
  - The CI image step: the model in the built image ranks a German pair, and onnxruntime logs no telemetry warning even with the image's variable removed. Without `lotse.llm`, the same grep finds the warning.
  - In the image, with 2 threads: about 0.16 s per 512-token pair, and memory levels out at 658 MiB over 10 varied requests.
- Verified, gate: 28 mutations, 26 caught. The 2 survivors are equivalent, since `keep` is at most `candidates`. `make check`: 342 unit tests. `make test-int`: 208 pass and 2 are skipped with the model; without it, 204 pass and 6 are skipped. `make audit` is clean, gitleaks is clean on the tree and the history, and actionlint passes.
- Not verified:
  - The reranker on the demo node.
  - The chart memory limit, which is slice 10.
  - Any caller, which is slice 8.
  - The quality gain, which is slice 9.

### 2026-12-22 · M2 slice 5 (retrieval modes and query rewrite)

- Plan change, recorded in `docs/pending.md` before the code: the search query stays in `documents.service`, which owns `chunks`, `documents` and `collections`. Moving it to `rag` would have had one module read another's tables, which AGENTS.md rules out. The slice 9 isolation tests stay where they were and still pass.
- `documents.service.search(..., mode=)`: `keyword` (words only, no vector needed), `vector` (the embedding only) or `hybrid` (both, fused by reciprocal rank; the default, unchanged). A parameter switches each side off; under a generic plan the switched-off HNSW scan shows as never executed. An unknown mode or a missing vector fails before the query runs.
- New module `modules/rag`:
  - `rewrite(gateway, prompts, ctx, question, history, turns=4, budget_seconds=3.0)` asks the cheap tier, with prompt `rag/rewrite` v1, for a standalone query built from the last turns (each clipped to 1,000 characters, in tags, as data). It never fails. It uses the raw question when there is no history (no model call), when the budget runs out, when no model answers or one rejects the request, and when the reply is unusable: empty, more than one line, or over 500 characters. It strips quotes. Each fallback is logged with its reason and no text.
  - `retrieve(session, principal, embeddings, query, mode)` checks `documents:read` before embedding, embeds the query only outside keyword mode, and calls the search.
- Settings `LOTSE_RAG_HISTORY_TURNS` (4) and `LOTSE_RAG_REWRITE_SECONDS` (3 s, longer than the spec's 300 ms because Ollama runs every tier; not measured yet).
- Verified: 21 unit tests for the rewrite: each fallback, the window of turns, clipping, the messages and limits sent, quotes, the length limit, the ledger row (purpose, cheap tier, prompt hash), logs without text, the permission check before embedding, and the mode checks. 7 isolation tests as `lotse_app`: keyword ranks by words alone and needs no vector, keyword without words finds nothing, vector ranks by the embedding alone, hybrid is the default, and every mode hides restricted collections and other tenants. 3 isolation tests for `retrieve`: keyword embeds nothing, the other modes embed the query once with the query prefix. 19 mutations each fail a test. A flaky gateway test from slice 3 was found and fixed; re-running slice 3's 21 mutations showed one had only been caught by the flake, so a settings test was added (`docs/what-broke.md`). `make check`: 293 unit tests; 202 integration and isolation tests pass, 2 skipped (the Ollama tests). Not verified: the rewrite prompt with a real model, and its latency.

### 2026-12-22 · M2 slice 4 (versioned prompts)

- `llm/prompts.py`: `Prompts.load(root)` reads `prompts/<module>/<name>/vN.md` once, at startup. Each version becomes a `Prompt` (name, version, text, hash); `get(name)` returns the highest version, `get(name, version)` an older one, `by_hash()` finds the version behind a ledger row. The text is the file with line endings unified and outer whitespace removed, and the hash is its sha256, so it changes with the content and with nothing else (a Windows checkout gives the same hash).
- Loading fails, with the path in the message, on: a missing directory, a file outside the layout (`v01.md`, `latest.md`, a deeper folder, upper case or hyphens in a name), an empty prompt, a file that is not UTF-8, or a name in `REQUIRED` without a file. Hidden files are skipped.
- The API loads the prompts first thing in its lifespan, before opening any connection, so a deployment without them never serves. Setting `LOTSE_PROMPTS_DIR`, default `prompts` relative to the working directory (`/app` in the image). The image now ships `prompts/`, and CI checks that the built image loads every required prompt.
- First prompt: `prompts/rag/rewrite/v1.md`, the query rewrite for slice 5. It treats the conversation as data, keeps the user's terms and language, adds nothing, and answers with the query only.
- AGENTS.md: published prompt files are never edited; a change is a new version.
- Verified: 24 new unit tests (the hash against sha256, content changes change it, line endings and outer whitespace do not, highest version live, unknown name or version, the missing-prompt message, the bad layouts, hidden files, non-UTF-8, a duplicate version, the API refusing to start without `rag/rewrite`). An integration test: the app starts with the repository's prompts. 16 mutations each fail a test; one survivor showed a redundant directory check, now folded into the file check. The image built locally loads its prompts and fails on a missing directory. actionlint passes. `make check`: 271 unit tests; 192 integration and isolation tests pass, 2 skipped (the Ollama tests). Not verified: the rewrite prompt with a model.

### 2026-12-21 · M2 slice 3 (gateway)

- Owner decision: Ollama backs every tier. Defaults `qwen2.5:3b` for `local` and `cheap`, `qwen2.5:7b` for `strong`, `llama3.1:8b` for `judge` (another family than the answering model). ADR 0009.
- Settings: `LOTSE_LLM_PROVIDERS` (OpenAI-compatible endpoints) and `LOTSE_LLM_TIERS` (per tier, an ordered list of provider, model and prices per million tokens), `LOTSE_LLM_PRICES_AS_OF`. Loading fails when a tier has no model or names an unknown provider.
- `llm/gateway.py`: `Gateway.complete(CallContext, LLMRequest)` walks the tier's targets: skip a provider whose breaker is open, retry transient errors, fall back to the next target, raise permanent errors at once, and `TransientProviderError` when nothing answered. `llm/retry.py`: 3 attempts, 0.5 s doubling to at most 4 s with jitter, `Retry-After` honoured up to 4 s and beyond that a hand-over to the fallback. `llm/breaker.py`: per provider, opens after 5 consecutive failures, one trial after 30 s.
- `llm/ledger.py`: `SqlLedger` writes one `llm_calls` row per answered call in its own tenant transaction: purpose, tier, model, tokens, cost (`llm/tiers.py`, rounded half up to a millionth of a dollar), latency, prompt hash, trace id. `FakeLedger` for tests.
- Verified: 47 unit tests, one or more per rule (prices and rounding, settings validation, backoff and cap, jitter bounds, `Retry-After` below, at and above the cap, breaker open, half-open single trial, reopen, release, fallback, no fallback on permanent errors, cancellation freeing the trial, request validation, logs without content). 3 integration tests against Postgres: one row with tokens, cost and the trace id of the current span; a job call without a user that fell back; no row when nothing answered. 21 mutations each fail a test. `make check`: 247 unit tests. Not verified: a real chat model behind the gateway.

### 2026-12-21 · M2 slice 2 (chat model client)

- `llm/client.py`: `OpenAICompatibleClient.complete(model, messages, max_output_tokens, temperature, json_schema)`, a `POST /chat/completions`. With a schema it asks for `response_format` `json_schema`; the caller validates the text anyway. Returns `Completion` (text, the requested model name, input and output tokens, finish reason). A refusal without text comes back as empty text with its finish reason; a missing finish reason is `unknown`, never `stop`. Usage is required, since the ledger and budgets depend on it.
- Embeddings and chat share one request path, so both classify errors the same way: timeouts, refused connections, 408, 429 and 5xx are transient, anything else permanent, and no message quotes a prompt or a response body. Transient errors now carry the endpoint's `Retry-After` (seconds or an HTTP date) for the gateway.
- `llm/fake.py`: `FakeChatClient`, scripted replies or exceptions in order, or an answer computed from the messages, with every call recorded.
- No streaming method: answers are validated JSON before display (spec section 10).
- Verified: 26 new unit tests against an httpx mock transport, and the 29 existing ones unchanged after the refactor. 9 mutations each fail a test (schema dropped, missing finish reason read as `stop`, `Retry-After` lost, negative or zone-less dates, no-choices check, null text, the token limit ignored, 429 permanent). An opt-in test against a real Ollama chat model (`LOTSE_TEST_OLLAMA_CHAT_MODEL`), skipped here. `make check`: 200 unit tests; 188 integration and isolation tests pass, 2 skipped (the Ollama tests). Not verified: any real chat model.

### 2026-12-21 · M2 plan and slice 1 (chat schema)

- M2 slice list and acceptance checks in `docs/pending.md`, with the owner decisions they need: models for the tiers (slice 3), the reranker (slice 6), and where the baseline runs (slice 9).
- Migration `0006`: `threads`, `messages`, `citations` and the usage ledger `llm_calls`, each with forced RLS and the `tenant_isolation` policy, and tenant-bound composite foreign keys as in `0002`.
  - A thread references its owner's membership, so ending a membership deletes the member's threads. Threads are private to their user; the chat service will filter on `user_id`.
  - History and the ledger are append-only: the app role may insert and read `messages`, `citations` and `llm_calls`, nothing more. Deletes arrive only through the foreign keys (thread, document, membership, tenant).
  - A citation names its chunk without a foreign key, so re-ingesting a document keeps history; it carries the document and collection, so deleting the document deletes the citation and reading history can check `collection_access` again.
  - The ledger holds no prompts or answers, no foreign key to users (spend survives a user's removal), and checks its formats: purpose, tier, prompt hash, trace id, non-negative cost, and a cache tier exactly when the tier is `cache`.
- Verified: 28 new isolation tests as `lotse_app` (reads, writes into another tenant, cross-tenant references, append-only rules, the three cascades, re-ingest keeping a citation, malformed ledger rows), and the gate now requires the four tables. 6 mutations of the migration each fail a test. Upgrade, downgrade and upgrade on a scratch database. `make check`: 174 unit tests; 188 integration and isolation tests pass, 1 skipped (the Ollama test).

### 2026-12-20 · M1 slice 10 (deploy pieces)

- ADR 0007: background jobs live in a Postgres table, not a broker (written after the fact for slices 3 and 4). ADR 0008: how pods reach S3. Owner decisions: the API and worker pods use the instance role, every other pod is kept from the metadata endpoint; Ollama on the demo waits.
- Terraform `modules/storage`: the files bucket, private (public access blocked, ACLs off), versioned with old versions kept 30 days, SSE-S3, TLS only, `prevent_destroy`. The node's metadata hop limit goes to 2; the instance role may get, put and delete under `tenants/` in that bucket and list it, nothing else in S3. First boot adds a NetworkPolicy to `kube-system` and `cert-manager` that blocks `169.254.169.254`. New output `files_bucket`.
- Chart: a worker Deployment (the API image running `python -m lotse.worker`, rolling update, a 1,260 s grace period above the 20-minute ingest timeout, no HTTP probes, read-only root filesystem, 1 GiB memory limit, concurrency 2), `embeddings.baseUrl` and `embeddings.model` values, and a NetworkPolicy blocking the metadata endpoint for every pod in the namespace except the API and worker. The database settings are one helper shared by the API and the worker; the API renders as before.
- CI image job: the worker starts, and the parser child answers with an empty environment.
- Runbook: post-deploy checks that only the API and worker reach the role, and a targeted destroy that keeps the bucket.
- Verified: `terraform fmt`, `validate` on both roots, and `terraform test`, 5 runs, 2 of them new: the bucket's settings, the hop limit, IMDSv2, the role's S3 scope. 5 mutations each fail a test (hop limit 1, bucket-wide object access, an S3 action in another statement, versioning suspended, one public access setting off). checkov: 145 passed, 0 failed. `helm lint`; the render validates against the Kubernetes 1.33 schemas (kubeconform, strict, 17 objects), as do the two first-boot policies. The image built locally runs the new CI checks, which fail when the parser module is missing. The worker container, run like the chart runs it (read-only, no capabilities) against the local stack: starts, waits for jobs, exits 0 on SIGTERM. actionlint passes. `make check` and `make test-int` unchanged (no application code changed).
- Not verified: anything on AWS or a cluster. Network policy enforcement, the hop limit, the role reaching S3 and the worker's memory are checked only after the first apply (`docs/runbooks/demo-deploy.md`).
- M1 is code complete: both halves of the exit gate pass locally (a 50-page PDF searchable in about 1 s with the fake embedder, and the SIGKILL test from slice 8).

### 2026-12-18 · M1 slice 9 (search check)

- `documents/service.py`: `search(session, principal, query, vector, collection_ids=None, k=30)`, a plain hybrid query to prove "searchable"; the real retrieval module is M2. The 30 nearest chunks by cosine distance and the 30 best full-text matches (`ts_rank_cd`, the question's words joined with OR in the `simple` configuration) are fused by reciprocal rank (k = 60). Each hit carries both ranks, so a test can tell which side found it.
- Access: only collections the caller may read (`collection_access`, ADR 0006), only `ready` documents, only chunks of the current version. Needs `documents:read`. Question words are reduced to letters and digits before `to_tsquery`, at most 32 of them, so no input reaches the query syntax.
- The query sets `hnsw.iterative_scan = strict_order` for its transaction. Without it an HNSW scan hands back `ef_search` (40) candidates, and if all of them sit in collections the caller may not read, the caller gets nothing.
- `backend/tests/pdf.py`: the PDF builder, shared by the parser and ingest tests.
- Verified, the M1 exit gate's first half: a question about an uploaded PDF returns its chunk first (first on both the vector and the word side), and a 50-page PDF (70 chunks) goes from upload through the real worker to a search hit in about 1 s locally, under the 60 s budget. Isolation tests as `lotse_app`: a member without a grant finds nothing in a restricted collection of 3,000 chunks crowding the index but does find the 3 open ones; a grant or `collections:manage` opens it; another tenant's chunks are never found; a `processing` document and a half-ingested version 2 are not found; words find a chunk the vector misses; the vector alone ranks when no word matches; the collection filter. 8 mutations each fail a test, after two survivors led to a new test and a change to the crowd test (see `docs/what-broke.md`). `make check`: 174 unit tests; 160 integration and isolation tests pass, 1 skipped (the Ollama test). Not verified: the 60 s check with real `nomic-embed-text` embeddings (it uses them when `LOTSE_TEST_OLLAMA_URL` is set) and the ranking quality of real embeddings.

### 2026-12-15 · M1 slice 8 (ingest handler)

- `modules/ingestion/pipeline.py`: the `ingest_document` job. It downloads the version's file (refused over 25 MB before reading), checks its SHA-256 against the registration, parses and chunks it in a child process, embeds new chunks in batches of 32 and commits each batch, then makes the version current in one transaction: chunks of other versions deleted, `current_version` set, status `ready`. Registered in the worker through `handlers_for(settings)`, with a 20-minute attempt timeout.
- Resumable: every committed batch survives a crash, timeout or lost lease, and the next attempt embeds only what is missing. Chunks whose hash the document already has (an earlier version, a repeated passage) reuse the stored embedding. A repeated attempt changes nothing.
- `modules/ingestion/runner.py`: the parser child gets the file on stdin, an empty environment and a 2 GiB address-space cap, and is killed when the 120-second parse timeout (or any cancellation) hits. A crash or garbled answer counts as an unreadable file.
- Failures the uploader can act on (not the declared type, encrypted, no text, missing or changed file, parse timeout) set the document `failed` with a reason in the new column `documents.failure_reason` (migration `0005`) and end the job as `failed`. Other errors, such as an embedding outage, are retried with backoff; the last attempt marks the document `failed` as well.
- The database steps live in `documents/service.py` (`ingest_source`, `prepare_chunks`, `add_chunks`, `finish_ingest`, `fail_ingest`), since the documents module owns those tables. They take the job's tenant session and no `Principal`: the job acts for the tenant, the permission was checked when the upload was completed.
- `core/storage.py`: `ObjectStore.get(tenant, key, max_bytes)`.
- Verified: 22 new integration tests and 9 new unit tests. The exit gate: a real worker process killed with SIGKILL after its first committed batch, then a second worker finishes the job (attempt 2) with 8 embeddings, 40 chunks and no duplicates. Also: batches and stored vectors, full text, rerun is a no-op, resume after cancellation, repeated passages inside and across batches, a new version reusing 39 of 40 embeddings, stale chunks after a chunking change, renamed and text-less files, missing and replaced files, parse timeout, outage then last attempt, skipped deleted documents, another tenant's job sees nothing, superseded and incomplete versions, duplicate inserts; the child's crash, garbage, environment and kill on cancel. 14 mutations each fail a test, after seven survivors of the first round led to five new tests and one fix (see `docs/what-broke.md`); one survivor is equivalent (dropping the already-stored filter only repeats inserts that `ON CONFLICT` ignores). Migration upgrade, downgrade, upgrade on a scratch database. `python -m lotse.worker` against the local stack: starts with the real handler, exits 0 on SIGTERM. `make check`: 165 unit tests; 151 integration and isolation tests pass, 1 skipped (the Ollama test). Not verified: ingestion with real Ollama embeddings.

### 2026-12-14 · M1 slice 7 (embeddings)

- New package `lotse/llm`. `client.py`: `OpenAICompatibleClient.embed(model, texts)`, a `POST /embeddings` against an OpenAI-compatible endpoint (Ollama locally). Timeouts, refused connections, 408, 429 and 5xx raise `TransientProviderError`; any other status or a malformed answer raises `ProviderError`. Errors never quote the input or the response body, and the parser's error (which would) is not chained.
- `embeddings.py`: `Embeddings.documents(texts)` and `.query(text)`. Callers say what a text is, not which model embeds it. Adds the `nomic-embed-text` task prefixes, embeds in batches of 32, and refuses vectors that do not fit `vector(768)`: wrong size, NaN or infinity, all zeros. `open_embeddings(settings)` builds it from the new `LOTSE_EMBED_*` settings (defaults suit Ollama on localhost).
- `fake.py`: `FakeEmbeddingClient`, hashed bags of words (deterministic, unit length, texts sharing words rank closer), with queued failures for outage tests.
- New import-linter contract: only `lotse.llm.client` imports httpx, which moved from the dev group to the runtime dependencies at the version already locked (0.28.1).
- Deviation from the spec sketch: `embed` takes no `timeout` argument. ruff's ASYNC109 forbids it on async functions, so the client takes the timeout once, as the httpx per-request timeout.
- Verified: 29 new unit tests against an httpx mock transport and the fake. 11 mutations each failed a test, after two tests were strengthened when their mutants survived: the content check now follows `__context__` as well as `__cause__`, and a timeout must be reported as one. Adding `import httpx` to a feature module breaks the new contract. `make check`: 156 unit tests, 5 contracts; 129 integration and isolation tests pass, 1 skipped (the Ollama test). Not verified: the optional test against a real Ollama, skipped here because the model registry is not reachable from the build session.

### 2026-12-14 · M1 slice 6 (parse and chunk)

- `modules/ingestion/parse.py`: bytes and the registered type in, sections (heading path, paragraphs) out. Markdown headings form paths like `Handbook > Time off > Accrual`, and code fences stay whole; plain text is one section; PDFs (pypdf 7.3.1, new dependency) take headings from their bookmarks, page by page, and words hyphenated across lines are joined. The content must match the registered type: a PDF, zip, executable or image renamed to `.md` or `.txt`, non-UTF-8 text, NUL bytes and a text file registered as PDF are refused. Encrypted, broken and over-500-page PDFs are refused too. All refusals raise `UnsupportedFile`, a `NonRetryable`.
- `modules/ingestion/chunk.py` per the spec: chunks never span sections, paragraphs are packed up to 400 tokens, consecutive chunks of a section share up to 60 tokens of whole tail sentences, a paragraph over the target is cut at sentence ends, then between words, then (a run of symbols) between characters. A heading without text gives no chunk. At most 5,000 chunks per document. The hash covers heading path and content.
- Verified: 33 new unit tests with PDFs built in the test (pages, bookmarks, encryption), including an oversized paragraph, an oversized sentence, a heading-only section and renamed files. 15 mutations each failed a test (fence handling, hyphen joining, encryption and page limits, type sniffing, heading levels, page merging, nested bookmarks, empty headings, overlap, hash input, chunk limit, last chunk, sentence and character cuts). A generated 500-page PDF (1.3 MB) parses and chunks in 1.3 s into 715 chunks of at most 396 tokens. `make check`: 127 unit tests.

### 2026-12-14 · M1 slice 5 (collections and upload API)

- `modules/documents`: `GET` and `POST /v1/collections` (cursor pages, names unique per tenant), `POST /v1/collections/{id}/documents` (registers the document and version 1, returns a presigned PUT bound to size, type and SHA-256), `POST /v1/documents/{id}/complete` (checks the stored size and SHA-256, then sets `processing` and enqueues `ingest_document` in one transaction, under a row lock).
- Accepted files: PDF, Markdown and plain text up to 25 MB, the types the M1 parsers will read. DOCX and HTML join with their parsers.
- The same file in the same collection is not registered twice: once uploaded it returns the existing document with nothing to upload; before its upload it returns a fresh URL for the same document. A stored file that differs from its registration is deleted and answered with 409.
- Collection access (ADR 0006): tenant collections are open to every member, restricted ones to granted users, admins see all through the new `collections:manage` permission. The rule is one SQL function, `collection_access`, in migration `0004`, for the API now and retrieval in M2. Hidden collections answer 404, like another tenant's.
- Verified: 13 new unit tests (request limits; permission checks before any database or store call) and 17 new integration and isolation tests (the full flow through the API, RustFS and Postgres; complete twice; a second complete racing an uncommitted first; the same file before and after upload; a changed file; complete before upload; another tenant's ids; restricted collections with and without grants; the creator's grant; unique names; pagination; invalid registrations; `collection_access` blind to another tenant's grants). Mutations caught: no row lock, no checksum comparison, write grants ignored. Upgrade, downgrade and upgrade on a scratch database. `make check`: 94 unit tests; 129 integration and isolation tests pass.

### 2026-12-10 · M1 slice 4 (worker process)

- `lotse/worker.py` and `make worker`: claims jobs up to `LOTSE_WORKER_CONCURRENCY` (default 4), runs each with its kind's timeout, extends the lease every third of it, and cancels the attempt when another worker took the job over (nothing is recorded then). SIGTERM or SIGINT stops claiming; running jobs finish first. A failed claim (database restarting) is logged and retried after the poll interval.
- `core/jobs.py`: the handler contract for feature modules, `JobContext` (the job, and transactions bound to its tenant) and `HandlerSpec` (handler and timeout). `tenant_session_for` now takes `user_id=None` for jobs, which act for no user. A job kind without a handler is retried and ends `dead`, so a deploy mistake raises the alert instead of failing quietly.
- Logs carry job id, tenant id, kind, attempt and the error type, never the error message (it may quote content; the message is stored in `jobs.last_error`).
- Verified: 10 integration tests: a job runs once and is done; a handler sees only its job's tenant and no user; errors are retried after backoff; `NonRetryable` fails the job; a timed-out attempt is cancelled and retried; a kind without a handler is retried; never more jobs at once than the concurrency; stopping lets the running job finish and claims nothing new; a lost lease cancels the attempt and records nothing; a real SIGTERM to `serve` lets the running job finish. Mutations caught: removing the drain on stop (two tests), and removing the cancel on a lost lease, which the first version of the test missed because the handler's own timeout fired first (fixed). Ran `python -m lotse.worker` against the local database: JSON log lines, exit code 0 on SIGTERM. `make check`: 81 unit tests; 112 integration and isolation tests pass.

### 2026-12-10 · M1 slice 3 (job queue)

- Migration `0003`: the `jobs` table with forced row-level security. `lotse_app` may only insert, so the API can add a job in its own transaction for its own tenant and nothing else. The worker reaches jobs of every tenant only through four `SECURITY DEFINER` functions granted to `lotse_platform` (`claim_job`, `extend_job_lease`, `complete_job`, `fail_job`), the same route as membership resolution (ADR 0002).
- Claiming: `FOR UPDATE SKIP LOCKED`, a 5-minute lease, expired leases claimable again, and tenants with fewer running jobs first (the spec's fairness rule). Every settling call carries the worker id: a worker whose lease was taken over cannot complete, fail or extend the job.
- `core/jobs.py`: `enqueue` (tenant taken from the session, never passed in), `backoff` (10 s, 40 s, 160 s, 640 s, then 40 min at most, 20 % jitter), `JobQueue`, `NonRetryable`.
- Deviations from the spec sketch: `tenant_id` is `NOT NULL` (every M1 job belongs to a tenant; relaxing it later is an expand step). A `NonRetryable` error ends as `failed`, running out of attempts as `dead`, so only `dead` needs an alert. A lease that expires on the last attempt makes the job `dead` instead of running it again, since it probably killed its worker. The payload must be a flat object of at most 2 KB: ids only, never content.
- Verified: 16 new unit tests (backoff schedule and jitter, payload rules); 21 new integration and isolation tests: an enqueued job is claimed with its tenant and payload, a rolled-back request leaves no job, no tenant context means no job, 3 pools making 30 concurrent claims over 20 jobs claim each exactly once, a row locked by another claim is skipped, an expired lease is reclaimed and fences the old worker, heartbeat, backoff, `dead` after 5 attempts, `failed` at once, fairness, payload limits, and the API role cannot read, change or claim jobs. Three mutations each failed their test: dropping `SKIP LOCKED`, dropping the worker check in `complete_job`, dropping the fairness order. Upgrade, downgrade and upgrade on a scratch database. `make check`: 81 unit tests; 102 integration and isolation tests pass.

### 2026-12-04 · M1 slice 2 (document schema)

- Decided by the owner: `nomic-embed-text`, 768 dimensions (ADR 0005).
- Migration `0002`: `collections`, `collection_grants`, `documents`, `document_versions` and `chunks` (`vector(768)`, generated `tsv` with the `simple` configuration, HNSW and GIN indexes). Each has forced row-level security with the `tenant_isolation` policy, is owned by `lotse_owner` and is granted to `lotse_app` only.
- Beyond the spec: every child row references its parent together with `tenant_id`. Foreign key checks bypass row-level security, so a plain reference would accept another tenant's id. A chunk's collection must be its document's collection, a grant needs a membership in the same tenant (and goes when the membership goes), and a version's object key must sit under its tenant's prefix.
- Verified: 32 new isolation tests as `lotse_app` (per table: reads see only the own tenant, updates and deletes cannot reach the other tenant, inserts and moves into it are refused; cross-tenant references, wrong collection, object key outside the tenant prefix, wrong vector size, full-text column, cascades). The gate now names the five tables. Weakening the documents key to a plain `REFERENCES collections(id)` made the cross-tenant test fail. Upgrade, downgrade and upgrade again on a scratch database. `make check`: 65 unit tests, 4 contracts; 81 integration and isolation tests pass.

### 2026-11-25 · dependencies and M1 slice 1 (object store)

- Dependencies: the five open Dependabot updates (#3, #5, #6, #7, #8) applied in one commit so the combination was tested once: FastAPI 0.165, Pydantic 2.14.4, SQLAlchemy 2.1.9, ruff 0.17.6, import-linter 2.17. Full suite passed with SQLAlchemy deprecation warnings as errors; `make audit` clean.
- Local object store: RustFS 1.0.6, pinned by digest, in `compose.yaml` and CI. MinIO no longer publishes images, SeaweedFS and S3Mock were not reachable, Garage needs a cluster bootstrap with no shell in its image. RustFS passed presigned PUT and GET, checksum rejection, range reads, expiry and per-key signatures before it was chosen.
- `core/storage.py`: keys under `tenants/<tenant_id>/`, checked on every operation before anything is signed or sent; presigned PUT that signs size, type and SHA-256, so the store rejects any other body; presigned GET; `head` returns size and stored SHA-256; idempotent `delete`; `ensure_bucket` for development. `make up` creates the bucket.
- New import-linter contract: only `core.storage` imports boto3 or botocore. Checked that a stray import breaks it.
- Chart and release script pass the bucket name (`objectStore.bucket`, required). Terraform computes the name; the bucket itself lands with slice 10.
- Verified: 19 new unit tests (key rules, refusal before any network call, signed headers), 4 new integration tests against RustFS (round trip, tampered body rejected, signature bound to its key, missing object and idempotent delete). `helm lint`, `terraform validate` and `test`, actionlint.

### 2026-11-19 · M0 · structured logs

- Landed: JSON log lines on stdout (`core/logging.py`, `backend/logging.json`, loaded by uvicorn with `--log-config`), and one access line per request from `RequestContextMiddleware` with method, path, status, duration, `request_id`, `trace_id`, `tenant_id` and `user_id`. Never the query string, headers or body. Successful probes are not logged. Closes the "access log" part of the middleware in spec sections 7 and 13.
- Deviation: the spec names structlog. The standard library's `logging` with a JSON formatter does the job without a new dependency, and the existing `logging.getLogger` calls keep working.
- Verified: 8 new unit and 2 new integration tests, including the spec's seeded-secret test (a token, query string and body never reach an application log line). Ran uvicorn with the config and a real Keycloak login: every stdout line was JSON, the access line held the tenant, and the token and query value did not appear. The image builds and logs JSON.

### 2026-11-18 · M0 · merged to main

- `m0-walking-skeleton` fast-forwarded into `main` after CI run 2 passed on every job. Deployment is still open (see `docs/pending.md`).

### 2026-11-18 · M0 · repository hygiene and M1 plan

- Landed: a `security` CI job (gitleaks on the pushed commits, `make audit` with pip-audit on the locked runtime dependencies), Dependabot for uv, GitHub Actions, the Docker base image and Terraform, a pull request template, and the M1 slice list in `docs/pending.md`.
- Verified: gitleaks over the full history found nothing (11 commits); `make audit` found no known vulnerabilities; actionlint passes on both workflows.
- Not done: branch protection and secret scanning are repository settings only the owner can change.

### 2026-11-16 · M0 · walking skeleton, all nine slices

Landed on the branch `m0-walking-skeleton`:

| Slice | What | Evidence from this session |
| --- | --- | --- |
| 1 Tooling | `pyproject.toml`, `uv.lock`, `Makefile` | `make check`: ruff, mypy strict, 3 import contracts, 32 unit tests |
| 2 Local stack | `compose.yaml`: Postgres, Redis, Keycloak | All three healthy; Keycloak issued a token with the right audience and user id |
| 3 CI | `ci.yml`: checks, tests, image build, Terraform and Helm checks | See the Actions tab for the branch |
| 4 Core | Settings, problem+json errors, UUIDv7, tracing, request id, health | Unit tests; `/readyz` returns 503 naming the failed store |
| 5 Schema | Roles, `tenants`, `users`, `memberships`, forced RLS | 26 isolation tests as the runtime roles; 4 of them prove the gate fails on an unprotected table |
| 6 Auth | RS256 validation, `Principal`, `GET /v1/me` | 14 integration tests; end to end with a real Keycloak login |
| 7 Image and chart | `api.Dockerfile`, `deploy/helm/lotse` | Image built and run as uid 10001; `helm lint`; every container run with the chart's settings in Docker, login succeeded |
| 8 Terraform and deploy | `deploy/terraform`, `deploy.yml`, release and smoke scripts | `fmt`, `validate`, 3 mocked plan tests, checkov 120 passed and 0 failed; smoke script tested locally. **Never applied to AWS** |
| 9 ADRs | `docs/decisions/0001` to `0004` | Written |

Not verified: anything that needs an AWS account or a Kubernetes cluster. The chart was never installed on a cluster (kind could not start in the build sandbox), and the node bootstrap, the release document and `deploy.yml` have never run. The M0 exit gate (login on the public URL) is therefore still open; the steps are in `docs/runbooks/demo-deploy.md`.

Problems hit are in `docs/what-broke.md`.

### 2026-11-16 · M0 · spec and owner decisions

- Landed: `docs/system-design.md` (the spec, personal planning notes removed), `LICENSE`.
- Decided by the owner: the name stays Lotse; MIT license; a new state bucket for this project; the demo stays deployed with a budget alarm and the instance stopped outside demo hours.
- Verified: the spec copy differs from the original only in the byline, two wording changes, the hours column and two removed lines.

### 2026-11-16 · M0 · repository prepared

- Landed: `AGENTS.md` (agent and project rules), `CLAUDE.md` (pointer to it), `README.md`, `.gitignore`, `.editorconfig`, `docs/progress.md`, `docs/pending.md`.
- Verified: files only, nothing to run. Checked that no secrets, account IDs or personal data are in the commit.
- Not done: no code, no CI, no infrastructure, design spec not committed.
- Next: owner decisions in `docs/pending.md`, then M0 slice 1.
