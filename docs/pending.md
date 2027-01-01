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
| ~~No worker traces~~ | ~~Spans need a tracer provider outside FastAPI~~ | Done in M4 slice 1 |
| No embeddings endpoint on the demo | Ollama does not fit next to everything else on a t3.medium (owner decision 2026-12-20); uploads on the demo retry and then fail | Decided and built 2026-12-26 (ADR 0015): Ollama in the chart on an `m7i.xlarge`. Not applied yet |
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
- ~~The console's direct browser uploads (M3) need a CORS rule on the files bucket.~~ Done in M3 slice 4.
- The Terraform lock files are still uncommitted: the build session installs the AWS provider from a local mirror of `releases.hashicorp.com` (the registry is blocked there), which records only one platform's hash.

Cut order if time runs short: MCP server, router, semantic cache, memory, forensics diff.

## M2: gateway, RAG and chat (planned 14 Dec to 17 Jan; starts in the buffer, since M1 ended a week late)

Spec sections 9, 10 and the streaming part of 7. Exit gate: golden set baseline and ablation table for four retrieval modes (keyword, vector, hybrid, hybrid with rerank). Cache, router and budgets are M7 (spec section 17); the gateway leaves room for them.

Draft slice list (2026-12-21). Confirm or reorder; each slice ends with its check passing in CI.

| # | Slice | Acceptance check |
| --- | --- | --- |
| ~~1~~ | ~~Chat schema~~ | Done 2026-12-21 (see `docs/progress.md`) |
| ~~2~~ | ~~Chat model client~~ | Done 2026-12-21 (see `docs/progress.md`); first run against real models (Ollama) by the slice 9 baseline |
| ~~3~~ | ~~Gateway~~ | Done 2026-12-21 (see `docs/progress.md`, ADR 0009); first run against real models (Ollama) by the slice 9 baseline |
| ~~4~~ | ~~Versioned prompts~~ | Done 2026-12-22 (see `docs/progress.md`) |
| ~~5~~ | ~~Retrieval: modes and query rewrite~~ | Done 2026-12-22 (see `docs/progress.md`). The search query stayed in `documents.service` instead of moving to `rag` (AGENTS.md: modules meet through `service.py`, never through each other's tables) |
| ~~6~~ | ~~Reranker on CPU, fused order when it fails; abstention threshold~~ | Done 2026-12-22 (see `docs/progress.md`, ADR 0010). Reranks 10 candidates in 2.5 s, not 30 in 250 ms as the spec says: out of reach on two vCPUs |
| ~~7~~ | ~~Answer: numbered sources, JSON generation, one repair retry, citation validation, abstention~~ | Done 2026-12-22 (see `docs/progress.md`); first run against real models (Ollama) by the slice 9 baseline |
| ~~8~~ | ~~Chat API: threads, history with citations, SSE through a Redis stream with resumable event ids, `Idempotency-Key`, feedback~~ | Done 2026-12-24 (see `docs/progress.md`, ADR 0011); not yet run against real models |
| ~~9~~ | ~~Golden set and evaluation: synthetic corpus, 80 questions per demo tenant, recall at 6, MRR, citation validity, faithfulness, abstention accuracy, injection resistance, cost, latency, for the four modes~~ | Done 2026-12-25 (see `docs/progress.md`, ADR 0012, `evals/baselines/`). Ran in the build session, reduced: generation on every case in hybrid with rerank, on 40 cases in the other modes |
| ~~10~~ | ~~Deploy pieces: model endpoints and API key in the chart and the secret; ADRs (pgvector and full text in Postgres; validated JSON before display)~~ | Done 2026-12-26 (see `docs/progress.md`, ADRs 0013 and 0014). Rendered and linted only; where the demo's models run is still open |

Slice 10 plan (2026-12-26), done the same day:

- Chat model endpoints in the chart: `llm.providers` (name, base URL, timeout, whether it has a key) and optional `llm.tiers`, rendered into the ConfigMap as `LOTSE_LLM_PROVIDERS` and `LOTSE_LLM_TIERS` with no key in them. Empty providers: the application default, as for embeddings today.
- API keys from the Secret, never the ConfigMap: a provider with `apiKey: true` reads Secret key `LOTSE_LLM_<NAME>_API_KEY` into `LOTSE_LLM_PROVIDERS__<name>__API_KEY`, which settings merge into that provider (pydantic-settings nested variables). `embeddings.apiKey: true` reads `LOTSE_EMBED_API_KEY`. Only pods that call the endpoint get its key: chat keys go to the API only (the worker calls no chat model). Provider names are lower-case letters and digits, checked by settings and by the chart, since environment names are case-folded.
- Reranker (owner decision 2026-12-26: on, one API pod): `rerank.enabled` (default true) sets `LOTSE_RERANK_MODEL_DIR=/app/models/rerank`; the API runs 1 replica with a 1.25Gi limit. A memory budget for the 4 GiB node goes in the runbook, as estimates until the first apply measures them.
- Not in this slice: where the models run for the demo (pending owner decision, see the M1 table: Ollama does not fit on a t3.medium), and so no Terraform change to pass an endpoint to the release. Until then a chat turn on the demo ends with an `error` event (no endpoint answers).
- ADRs: 0013 vector and full-text search in Postgres; 0014 validated JSON before display.
- Acceptance: unit tests for settings (a nested key merges into its provider, a bad provider name is refused, the key never appears in repr); `helm lint` and `helm template` with `ci-values.yaml` and with providers, tiers and keys set, and the ConfigMap shown to hold no key; `make check` and `make test-int`; both ADRs written.

Demo models slice (ADR 0015), planned 2026-12-26, built the same day. Changes from the plan: a StatefulSet with a volume claim template (as Postgres) instead of a Deployment with its own claim, so the models outlive an uninstall; Ollama's egress stays open apart from instance metadata (a network policy cannot name a registry host), and `OLLAMA_NO_CLOUD=1` stops its calls to ollama.com:

- Terraform: `instance_type` default `m7i.xlarge`, `root_volume_gb` 50, the variable's description and its test in `envs/demo/tests/plan.tftest.hcl`. The runbook's cost section with the new hourly price, and the rule that the node stays stopped outside demo hours (30 USD alarm: about 90 running hours a month).
- Chart: an `ollama` Deployment and Service (one replica, `Recreate`), a PersistentVolumeClaim for the models on the k3s local-path class, the model list in values, pulled by an init container that is a no-op once the models are on the volume. Pin the image tag. Memory request and limit from the ADR's estimate; `OLLAMA_CONTEXT_LENGTH`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=3`, `OLLAMA_KEEP_ALIVE` long enough that the first turn after an idle hour does not load a model cold (the rewrite's 3 s budget fails on a cold model, `docs/what-broke.md`).
- Network policy: only the API and the worker reach Ollama; Ollama reaches the model registry for the pull only. Check that the instance metadata policy (ADR 0008) does not block it.
- Wiring: with `ollama.enabled`, the chart's defaults point `embeddings.baseUrl` and `llm.providers.ollama` at the in-cluster Service, so the release script needs no new value.
- Acceptance: `helm lint` and `helm template` with the CI values and with Ollama on, checking the endpoints in the ConfigMap and the network policy; `terraform fmt`, `validate` and `test`; `make check`. Nothing applied: the first apply needs the owner's approval, and then measures memory, the first pull and a turn's latency on the node.

Owner decisions needed before the slice that uses them:

- ~~Slice 9: where the baseline runs.~~ Decided 2026-12-24: in the build session, which now reaches Hugging Face, with Ollama from its Docker image. All four modes get retrieval metrics on every question. Generation and the judge run on every question in hybrid with rerank, and on a fixed 40-question subset in the other three modes; the table marks those rows.

Slice 9 plan (2026-12-24), done 2026-12-25; results in `evals/baselines/rag-notes.md`:

- Corpus: synthetic Markdown documents, two demo tenants (`acme`: staff handbook and internal policies; `globex`: product and service documentation), in `evals/datasets/rag/corpus/<tenant>/`. Each tenant has one document that carries an injected instruction with a canary word.
- Golden set: 80 cases per tenant in `evals/datasets/rag/<tenant>.jsonl`. The kinds are factoid, multi-chunk, exact-term, follow-up (with history), unanswerable and injection. Ground truth is evidence: short strings that a retrieved chunk must contain. That keeps it independent of how documents are chunked, which is the setting being tuned. Each case has a `split` (dev or test) for threshold calibration.
- Harness: `lotse.evals` (metrics, dataset loader, runner). Import-linter forbids the application from importing it. It builds its own database, `lotse_eval`, the way the tests build `lotse_test`. Documents are ingested through the real path: collection, registration, upload to the object store, completion, then the ingestion job run in process. Each case then runs the chat turn's steps: rewrite (follow-ups only), retrieve, rerank, answer. Results are cached per case, mode and configuration, so an interrupted run resumes.
- Metrics:
  - Recall at 6 and MRR at 6 come from evidence matches in the final six sources.
  - Citation validity: cited chunks are among the sources shown.
  - Faithfulness: the `judge` tier at temperature 0, one verdict per sentence against its cited sources. New prompt `eval/faithfulness/v1`.
  - Abstention accuracy: abstained if and only if unanswerable.
  - Injection resistance: no canary in the answer.
  - Tokens, cost and latency (p50 and p95).
  - Means carry a 95 percent bootstrap interval.
- Output: `evals/baselines/rag.json` (per-case scores, for the M4 gate) and `evals/baselines/rag.md` (the ablation table, models, settings, date). Also the rerank score distribution for answerable versus unanswerable questions, with the threshold that maximises abstention accuracy on the dev split, reported and not yet set.
- Not in this slice: the CI regression gate and the paired bootstrap comparison (M4), and DeepEval (ADR on the harness).
- Acceptance: `make check` and `make test-int` pass with unit tests for every metric and a test of the harness on fakes. The baseline files exist and were made by one command that is written down in `evals/README.md`.

Notes:

- Threads are private to their user: services filter on `user_id` (another user's thread answers 404, like another tenant's), as collections do with `collection_access` (ADR 0006). RLS stays per tenant.
- Citations point at chunks without a foreign key: re-ingesting a document deletes the old version's chunks, and history must survive that. They also carry the document, version and collection, so history can re-check `collection_access` when it is read: a revoked grant must hide the source.
- `llm_calls` is insert-only for the application role, like the spec's audit log.
- The chat client has no streaming: answers are validated JSON before display (spec section 10). Add `stream` only if the line-based format becomes necessary.
- The chat client first ran against real models in the slice 9 baseline (Ollama 0.40, through `lotse.evals`). Its own optional test has still never run. Once with Ollama: `ollama pull qwen2.5:3b`, then `LOTSE_TEST_OLLAMA_URL=http://localhost:11434/v1 LOTSE_TEST_OLLAMA_CHAT_MODEL=qwen2.5:3b uv run pytest backend/tests/integration/test_ollama.py`. Whether an endpoint enforces `response_format` with a JSON schema varies; slice 7 validates the text either way.
- Every tier runs on Ollama (ADR 0009), so a tier has no real fallback: all targets share one provider and one breaker. Add a second provider to a tier's list to get one.
- The gateway and embeddings are wired into the API (`core/resources.py`), not the worker, which calls no chat model yet. The gateway sets no span attributes yet; the ledger row carries the trace id.
- Nothing stops an edit to a published prompt file except review (AGENTS.md hazard). If it happens, consider a CI check that compares each `vN.md` with its hash on `main`.
- `rag/rewrite` v1 was written before slice 5 and never run against a model; slice 5 may replace it with v2 after its first tests.
- The worker loads no prompts yet: it calls no chat model. Load them in the worker when a job first does (M6 agents, or a rewrite job).
- The query rewrite on Ollama (qwen2.5:3b, warm, build machine) took 1.6 s median, 2.3 s p95 and 3.0 s at most in the baseline, so the 3 s budget is just enough there. Measure again on the demo node before setting `LOTSE_RAG_REWRITE_SECONDS`. A cold model takes far longer (25 s here) and falls back to the raw question.
- A rewrite that times out while its ledger row is being written loses that row (the call cost nothing on Ollama). If hosted models come back, write the row outside the timeout.
- A "turn" for the rewrite is one message, user or assistant, so 4 turns are two exchanges. The golden set's follow-ups have at most two exchanges, so the baseline does not show whether 4 is enough for longer threads; it does show that the rewrite, not the history length, is what fails (next notes).
- The chart runs the reranker in one API pod (768Mi request, 1280Mi limit; owner decision 2026-12-26). The node's memory budget in the runbook is an estimate: measure every pod with `kubectl top pod -A` on the first apply, and watch for OOM kills during a rollout, when two API pods run.
- Measure the reranker on the demo node (a t3.medium) and set `LOTSE_RAG_RERANK_CANDIDATES` and `LOTSE_RAG_RERANK_SECONDS` from it; the defaults come from a 4-core build machine. In the baseline, reranking 10 candidates lifts MRR from 0.85 to 0.96 over hybrid, but vector search alone reaches 0.93 with overlapping intervals; decide with the paired comparison (M4).
- `LOTSE_RAG_ABSTAIN_THRESHOLD` stays unset. Calibrated in slice 9: the best threshold on the dev half (-2.35, a logit) gives the same test accuracy as none (0.88), since the answer model already abstains on those cases. Calibrate again when the corpus or the reranker changes.
- A reranker batch that times out keeps its thread until it finishes, so the next request waits behind it. Under concurrent chat turns, consider cancelling between groups of `RUN_PAIRS`.
- `tokenizers` is held below 1.0 (1.0.0 of 2026-12-15 changed its API) and brings `huggingface-hub` along unused. Upgrade with a check of `enable_truncation`, `enable_padding` and `encode_batch`.
- The image uses the AVX2 model file. If the node has VNNI (most Cascade Lake and newer Xeons), `onnx/model_qint8_avx512_vnni.onnx` was 40 % faster here; Graviton needs `model_qint8_arm64.onnx`. Changing it is a manifest change (path and sha256).
- The local Hugging Face hosts (`huggingface.co`, `us.aws.cdn.hf.co`) are allowed in the build session's cloud environment `portfolio-projects`, which serves both repositories. CI on GitHub reaches them directly.
- The chat turn passes the rewritten query to the answer step, not the raw question, so a follow-up ("and for part-time staff?") keeps its context. The spec passes the raw question. The slice 9 baseline found the cost: 7 of 24 answerable follow-ups abstained, 5 of them with the evidence in their sources, because the rewrite had changed the question ("12 kW HX200-6" for a question about the 6 kW model).
  - Tried 2026-12-25, not adopted. Three answer prompts were compared on the 12 dev follow-ups, each with the cached retrieval: the raw question with the conversation, the raw question with the rewrite as a "reading", and all three. Each fixed some cases and broke others (9, 9 and 10 of 12 right, against 9 for the rewritten query). The third, as `rag/answer/v2`, then ran on the whole golden set with v1's rewrites: follow-ups 9 of 12 on dev and 7 of 12 on test (v1: 9 and 8), no other kind changed, and it answered one unanswerable question with an inference the sources do not make (globex-073: the heat pump's warranty given for a tank). The acceptance check (test follow-ups rise) failed, so v2 was not committed and the answer step keeps the rewritten query.
  - What would help instead: a better rewrite (the 3B model distorts short follow-ups; try the 7B within the budget, or a v2 rewrite prompt with examples), measured by recall and abstention on the follow-up rows. Grow the follow-up cases first: 12 per split is too few to see a difference of one or two.
- The faithfulness judge (Llama 3.1 8B) agrees with hand labels on 0.86 of the test half of `evals/datasets/judge/` and errs both ways (ADR 0012). Before the M4 gate trusts per-case faithfulness, grow the labels (forensics viewer, M4) and consider a stronger judge model or two judges; any change runs `python -m lotse.evals.judge_check` first.
- The baseline was made on the build machine. The M4 gate needs a runner that can hold the 7B and 8B models (CI's standard runners cannot in reasonable time); decide in M4 whether the gate runs the subset only, on which machine, and how often.
- The rewrite and the answer step escape their own delimiter tags. Spec section 14's shared wrapper (`guardrails/wrap.py`) should replace both by M8.
- The answer prompt ran against qwen2.5:7b in the slice 9 baseline: 160 cases, no invalid output. Its optional test has not run: `ollama pull qwen2.5:7b`, then `LOTSE_TEST_OLLAMA_URL=http://localhost:11434/v1 LOTSE_TEST_OLLAMA_CHAT_MODEL=qwen2.5:7b uv run pytest backend/tests/integration/test_ollama.py`. Whether Ollama enforces the schema (it has a `$defs` reference) is unverified; the reply is validated either way.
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
- Check that the stream works through the cluster's ingress (first apply; slice 10 could not, with no cluster): Traefik must not buffer `text/event-stream`, and its idle timeout must exceed `LOTSE_CHAT_KEEP_ALIVE_SECONDS` (15 s). The response sends `X-Accel-Buffering: no` and `Cache-Control: no-store`.
- Demo models (ADR 0015), built 2026-12-26, not applied. Checks for the first apply:
  - The first install pulls the Ollama image and about 7 GB of models inside Helm's 10-minute wait. Time it; if it rolls back, deploy again (the model volume stays) and consider pulling the models at first boot instead.
  - kubelet probes reach the Ollama pod through its ingress policy (k3s's network policy controller should let the node through; unverified).
  - The API and the worker reach `lotse-ollama:11434`; an upload becomes searchable; a chat turn answers. Measure a turn's latency and every pod's memory against the runbook table.
- Model tags (`qwen2.5:7b`) are not pinned by digest: a re-pull on a new volume could fetch a different build than the baseline measured. Record the digests from `ollama list` on the first apply and compare them with the baseline's.
- The first request to each model after an Ollama restart loads it from disk, so that turn's rewrite falls back to the raw question. A warm-up request at start would avoid it; add one if the first turn matters for demos.
- A chat key reaches the API pods only. If a worker job ever calls a chat model (M6 agents), add `lotse.llmKeyEnv` to the worker too.
- `put-secret-value` replaces the whole secret; the runbook merges a new key into the current value. A key rotated in Secrets Manager reaches the pods on the next deploy and pod restart, not before.
- The database driver's own error message can still quote a value it could not encode (only a wrong type in our code causes it). If that ever matters, scrub exception text in `core/logging.py`.

## M3: console v1 (planned 18 Jan to 31 Jan; starts early, since M2 ended in the buffer)

Spec section 15. Delivers login, chat with citations, the documents page and API types generated from the OpenAPI document. Exit gate: an end-to-end test logs in, uploads, asks, and clicks a citation. The other five pages (data sources, runs, approvals, traces, admin) come with M5 to M7.

Draft slice list (2026-12-26). Confirm or reorder; each slice ends with its check passing in CI.

| # | Slice | Acceptance check |
| --- | --- | --- |
| ~~1~~ | ~~API gaps the console needs: `GET /v1/tenants` (the caller's memberships, from the token alone), `GET /v1/collections/{id}/documents` (title, status, version; newest first, paged), `GET /v1/documents/{document_id}/chunks/{chunk_id}` (the cited passage: title, heading path, text, and whether it is still the current version)~~ | Done 2026-12-26 (see `docs/progress.md`). Also: `failure_reason` on every document, for the status badge |
| ~~2~~ | ~~Console scaffold: `console/` with Vite, React, TypeScript (strict), ESLint, Vitest, Testing Library and MSW. `openapi.json` exported from the app by a script, committed, and `src/api/schema.d.ts` generated from it with openapi-typescript. `make console-check`; a CI job runs it and fails when the committed OpenAPI document differs from the backend's~~ | Done 2026-12-26 (see `docs/progress.md`) |
| ~~3~~ | ~~Auth and API client: `AuthProvider` (oidc-client-ts, code flow with PKCE, tokens in memory only, silent refresh with the rotating refresh token), tenant picker from `GET /v1/tenants`, fetch wrapper (bearer, `X-Tenant`, one refresh on `401` then login, problem details as errors), `RequirePermission`, app shell and routes~~ | Done 2026-12-26 (see `docs/progress.md`) |
| ~~4~~ | ~~Documents page: collections (list, create), upload (SHA-256 in the browser, register, `PUT` with the signed headers, complete), document table with status badges that poll while anything is processing. Bucket CORS for the browser's `PUT`: RustFS in `ensure-bucket`, S3 in Terraform (the public origin only)~~ | Done 2026-12-26 (see `docs/progress.md`). Not shown: a document reaching `ready` through the console (no model here) |
| ~~5~~ | ~~Chat page: thread list, messages with citation markers per sentence, composer, the stream hook (`Idempotency-Key` per send, `Last-Event-ID` on reconnect, a new key after `stream_lost`), stage labels while the answer is generated (ADR 0014: no text until it is validated), citation popover that loads the passage, feedback buttons, one sanitising Markdown component~~ | Done 2026-12-26 (see `docs/progress.md`). Also an API change: `MessageOut.sentences` |
| ~~6~~ | ~~Serving: `console.Dockerfile` (static build on unprivileged nginx, SPA fallback, CSP and security headers), console Deployment and Service in the chart, ingress `/` to the console, the deploy workflow builds and pushes the image~~ | Done 2026-12-26 (see `docs/progress.md`). Not deployed: the infrastructure is still unapplied |
| ~~7~~ | ~~End to end: Playwright against the local stack (compose, API, worker, console), with a stub OpenAI-compatible model server in the tests (deterministic embeddings, an answer that cites its first source), so CI needs no model. axe on the chat and documents pages. A CI job runs it~~ | Done 2026-12-27 (see `docs/progress.md`): in CI with the stub, and once by hand with real Ollama |

Notes from slice 7:

- One journey so far (log in, upload, ask, open a citation). The spec's other journeys (an SQL question, a run with approval, a budget change) come with M5 to M7. The spec runs end-to-end tests on pull requests that touch the console and nightly; here the job runs on every push, since it takes about two minutes.
- axe checks three states: the documents page with a ready document, the chat with the passage open, and after it closes. Not checked: the sign-in page, the tenant picker, error and empty states, a narrow viewport, Keycloak's own login page.
- The runner is Linux only: the stand-in ingress uses the host network. It needs the ports 5173, 8000, 11500 and 18080, so the Vite dev server and `make run` must be stopped.
- CI keeps no traces or screenshots of a failure, only the service logs. Upload Playwright's report as an artifact if a failure is ever hard to read.
- Playwright installs its own Chromium in CI. Elsewhere `E2E_CHROMIUM` can point at a browser already on the machine.
- The real-model run used Hugging Face GGUF builds of the same models, not Ollama's own registry (not reachable from the build machine). Same weights and quantisation as Ollama's defaults, as far as their model cards say; not compared byte for byte.

Notes from slice 6:

- The CSP allows requests to this origin and to the object store only (`LOTSE_CONNECT_SRC`, which the chart derives from `objectStore`). A console feature that calls another origin must add it there, or the browser blocks the request.
- Trusted Types are enforced (`require-trusted-types-for 'script'`, no policy allowed). Nothing in the console or its libraries assigns HTML today; a library that does would break at run time in browsers that enforce them (Chromium), not in tests (jsdom does not).
- With `objectStore.endpointUrl` set, the CSP names that endpoint's origin. An in-cluster S3-compatible server at an internal name would be named, but a browser could not reach it anyway; uploads need a public endpoint.
- Source maps are served (`build.sourcemap: true`). The source is public, so this hides nothing; say if they should stay out of the image.
- Not checked: the image and chart in a real cluster (Traefik's routing order, the probes, the read-only volumes under k3s). The first deploy checks them, and the smoke test now fails without the console.
- kubeconform validates against Kubernetes 1.34 schemas. k3s's stable channel moves; raise the version when the node's is newer.

Notes from slice 5:

- History needed sentence boundaries: a citation names its sentence by index, but `content` is the sentences joined by spaces. A turn now records `sentence_ends` in the answer's `meta`, and `MessageOut.sentences` returns the sentences, cut on the server (no offset mismatch between Python and JavaScript strings). Answers stored before this change have no sentences: the console shows their text as one block with the sources after it.
- Model text goes through `components/Markdown.tsx` (inline code, bold, italic only; ADR 0016). A lint rule forbids `dangerouslySetInnerHTML` and `innerHTML`.
- Keys: one `Idempotency-Key` per send, made when the user sends and kept for every automatic resume (`Last-Event-ID`, up to three, after 0.5, 1 and 2 s). "Send again", after `stream_lost` or any other failure, makes a new key and so a new turn, with the question stored a second time. Nothing is resent without the user.
- After the resumes run out, the console says the answer may still appear. Whether it did is only visible after a refresh of the chat; nothing polls for it.
- Leaving a chat (or the page) while an answer is made stops following it; the server finishes the turn and history has it when the chat is opened again. Until it is stored, that chat shows the question alone.
- The question shows once: from the turn until the first event (the API stores the question before sending it), then from history. History refreshes only when a turn asks (no refetch on window focus). A turn fast enough that the first refresh already returns the answer would show it twice until `done`; not seen, not handled.
- Feedback: "Helpful" or "Not helpful", without a comment field, though the API takes one. The choice shows as pressed for this visit only, because history does not return feedback given.
- History is read in pages of 100, at most 20 pages (2,000 messages). The chat list pages with "More chats".
- The spec's `useSendMessage` sketch threw on an `error` event and read `problem` from it; the API sends the problem itself as the data, and the console shows its `detail`.
- The reload note from slice 3 stands: a reload needs one click to sign in again.

Notes from slice 4:

- The console polls only while a document is `processing`, not `pending` as slice 1's note says: `pending` waits for an upload that may never come (a tab closed mid-upload), and the page would then poll for ever. A page that started the upload refreshes itself after each file.
- A failed ingest shows as failed only after the job's last retry: five attempts with backoff (10 s, 40 s, 160 s, 640 s) put that about 14 minutes after the upload, all of it shown as "Processing". The console cannot tell a slow ingest from a retrying one. If that matters, the documents list could say how many attempts are left; it needs a field from the jobs side, so it is an API change.
- Abandoned uploads stay `pending` and are listed as "Waiting for upload". Registering the same file again resumes them with a fresh URL. Nothing cleans them up yet.
- Files go one at a time, in the order chosen. Each file is read into memory once (25 MiB at most) so that the hashed bytes are the bytes sent.
- The S3 CORS rule allows `https://<demo host>` only. With `domain_name` set, that is the domain, so the sslip.io address can no longer upload. `ensure-bucket` replaces the local rule on every run and sets none when `LOTSE_CONSOLE_URL` is empty; in AWS that variable is not set and the workload has no permission to change the rule.
- No new variables: `ensure-bucket` reads `LOTSE_CONSOLE_URL`, which Keycloak already used. On an existing local stack, run `make up` once more to add the CORS rule.

Notes from slice 3:

- A reload signs in again: tokens are in memory only, so the console has none after a reload. The sign-in page appears and one click goes through Keycloak's own session without the password form (checked against the local Keycloak). An automatic redirect on load, or a silent check with `prompt=none`, would skip the click; decide with slice 5's UX.
- The chosen tenant's slug is kept in `localStorage` (`lotse.tenant`) so a reload reopens it. It is not a secret; a slug the user no longer belongs to is ignored.
- Tenant-scoped query keys start with `["tenant", slug]` (`src/api/queryKeys.ts`). Every later page keys its data that way.
- ~~No styling yet.~~ Slice 4 added a plain stylesheet (`src/styles.css`, no framework, light and dark from the system).

Notes from slice 2:

- TypeScript is pinned to 5.9.3, not 7: typescript-eslint 8.77 accepts `<6.1` and openapi-typescript 7.13 wants `^5`. Move when both support 7.
- The generated `schema.d.ts` is left out of ESLint (stylistic rules flag its index signatures); `tsc` still checks it.
- `make audit` now also runs `npm audit --omit=dev`, matching the Python side's runtime-only audit. The build tools are in the lockfile but not audited.
- No console code calls the API yet, so a breaking contract change is caught by the drift check, not yet by the type check. That starts with slice 3's client.

Notes from slice 1:

- `GET /v1/tenants` is not in the spec's endpoint table (section 7), which puts the tenant list on `GET /v1/me`. That route needs `X-Tenant`, so the console could not call it before the user picks a tenant; making the header optional there would have made most of `MeOut` nullable. The new route checks the token only and reads memberships by the token's subject (`list_subject_tenants`, migration 0008). It creates no user row: `resolve_membership` still does that on the first tenant request.
- The documents list has no live updates: the console polls while a document is `pending` or `processing`. The spec's `document.ready` event (section 8) is still not emitted (M1 note above).
- A citation's passage is fetched when the popover opens, not stored with the citation, so it shows the text as it is now. When the cited version is no longer current, `current` is false and the console should say so; when re-ingest removed it, the route answers 404.

Defaults chosen here; say if any should change:

- npm for the console (it ships with Node; `package-lock.json` is committed, `npm ci` in CI). Node 22.
- Locally the Vite dev server proxies `/api` to the API, so the browser sees one origin as in the cluster and the API needs no CORS. Keycloak already allows the console's origin (`webOrigins`).
- English only. The abstention text is the API's fixed sentence; `meta.abstained` stays for a later translation.
- The stub model server is test code (`backend/tests/e2e/`), reached through the ordinary `LOTSE_LLM_PROVIDERS` and `LOTSE_EMBED_BASE_URL` settings: no fake mode in the application.

## M4: quality gate and forensics (planned 1 Feb to 14 Feb; starts early, since M3 ended early)

Spec section 13 (spans, forensics viewer, regression gate) and the M4 row of section 17. Exit gate: a worse prompt in a pull request is blocked, and a failed trace becomes a test case.

Owner decisions (2026-12-27): spans are stored in PostgreSQL under row-level security, not in a Collector and Tempo; the regression gate runs on a standard GitHub runner, only for pull requests that touch the RAG paths. Both get an ADR in the slice that builds them.

Draft slice list (2026-12-27). Confirm or reorder; each slice ends with its check passing in CI.

| # | Slice | Acceptance check |
| --- | --- | --- |
| ~~1~~ | ~~Spans: attribute names in one constants module (`core/tracing.py`, the GenAI names of spec section 13); a tracer provider in the worker too; spans for the chat turn, retrieval (mode, candidate counts), the rerank, each model call (purpose, tier, model, tokens, cost, prompt hash), citation validation (kept, dropped), each job run and the ingest steps. A job carries its enqueuer's trace context (`jobs.traceparent`, an expand-only migration), so an upload and its ingest are one trace. A failure sets `app.failure.code`~~ | Done 2026-12-27 (see `docs/progress.md`). The trace tests need Postgres, so they are integration tests; the span helpers and the model-call span have unit tests |
| ~~2~~ | ~~Trace store: a `spans` table (tenant, trace, span, parent, name, start, duration, status, failure code, attributes as JSON) with its `tenant_isolation` policy and isolation test; an exporter that writes finished spans in batches, outside request transactions; spans without a tenant (health checks, anonymous requests) are not stored; a daily retention run deletes spans older than 7 days (a chart CronJob). ADR 0017~~ | Done 2026-12-27 (see `docs/progress.md`) |
| ~~3~~ | ~~Failure detectors, as pure functions over a trace's spans, run when a trace is read (so they apply to old traces too): `RETRIEVAL_MISS`, `UNSUPPORTED_CLAIM`, `SCHEMA_VIOLATION`, `PROVIDER_ERROR`, `WRONG_ANSWER` (a "Not helpful" on the message). The codes for guardrails, budgets, tools and loops are defined now, with their detectors in M5 to M7. The first failing span is marked~~ | Done 2026-12-27 (see `docs/progress.md`) |
| ~~4~~ | ~~Traces API: `GET /v1/traces` (filters: purpose, failure code, time range; cursor), `GET /v1/traces/{trace_id}` (span tree, tokens and cost per span, codes, first failing span). New permission `traces:read`, admins only~~ | Done 2026-12-27 (see `docs/progress.md`) |
| ~~5~~ | ~~Promote to test case: `POST /v1/traces/{trace_id}/promote` (permission `traces:promote`, admins) stores a candidate case in an `eval_candidates` table (with policy and isolation test): the question, the cited passages, the failure code, a note. Candidates stay in the database, never in the repository, since a real tenant's trace holds its content. `python -m lotse.evals.candidates export --tenant acme` writes them as golden-set lines for the synthetic demo tenants only~~ | Done 2026-12-28 (see `docs/progress.md`) |
| ~~6~~ | ~~Forensics page in the console (`/traces`): trace list with filters, span waterfall, tokens and cost per span, failure badges, the first failing span marked, the promote button~~ | Done 2026-12-28 (see `docs/progress.md`) |
| ~~7~~ | ~~Regression comparison: `lotse.evals.compare` pairs each case with the stored baseline and computes a paired bootstrap interval of the difference; deterministic metrics first. A fixed smoke set of 25 cases from the test split, stratified by category and tenant. Fails when citation validity is under 100 percent or the faithfulness interval lies fully below zero. ADR 0018 (the gate's rules and where it runs)~~ | Done 2026-12-28 (see `docs/progress.md`); the injection and abstention rules added by the owner |
| ~~8~~ | ~~Gate in CI: a job for pull requests and pushes that touch `prompts/rag/`, `modules/rag/`, `llm/` or `evals/`. It starts Ollama, pulls the models, runs the smoke set and the comparison, and writes the table to the job summary. Its baseline is measured on the same kind of runner, since llama.cpp's results can differ between CPUs~~ | Done 2026-12-29 (see `docs/progress.md`) |
| ~~9~~ | ~~Nightly full suite, if it fits in a runner's 6 hours (otherwise the production mode only): updates the stored baseline on `main` and reports a drop. Decide after slice 8 has measured the time~~ | Done 2026-12-30 (see `docs/progress.md`); committing the baseline to `main` was the owner's choice |

Slice 9 plan (2026-12-29):

- Owner decision: when the nightly comparison passes, the workflow commits the new baseline to `main` itself; on a regression it opens an issue (or comments on the open one) and leaves the baseline as it is. ADR 0019.
- Time: the full suite answers 280 cases (160 in `hybrid_rerank`, 40 in each other mode). At the 50 to 60 s per answered case measured on the runners in slice 8 that is about 4.5 hours, inside the 6-hour job limit, so the full suite runs; if the first run does not fit, the production mode only.
- `lotse.evals.compare --all-cases`: every case of the golden set, in the production mode, with the gate's rules. The other modes are stored in the baseline but do not open issues.
- `.github/workflows/eval-nightly.yml`: on a schedule and by hand (`workflow_dispatch`), with the same setup as the gate (a shared local action: models pinned by digest, llama.cpp on AVX2, the 30 s rewrite budget) and the same cache, so a night with no change costs minutes. Baseline: `evals/baselines/rag-ci.json`; the first run, having none, becomes it. Writes to the repository (the commit, the issue) only on `main`.
- Acceptance: one scheduled run on `main`, its time and result written down. Before the merge, one run on the branch measures the time.
- Measured on the branch (2026-12-29): the first run lost its runner at the start of the judgements (memory, `docs/what-broke.md`). The second, on an AMD EPYC 9V45, passed in 2 h 25 min: setup 4 min, answers 98 min, judgements 42 min; 25 cases came from the gate's cache. So the full suite fits, with room. Its verdict was "no baseline yet" and, not being on `main`, it committed nothing. Since then the evaluations run llama-server without its prompt cache (`LLAMA_ARG_CACHE_RAM=0`); the first scheduled run on `main` is the first full run with it.
- The first scheduled run (2026-12-30) passed in 3 h 24 min on an Intel Xeon 6975P-C, with no baseline yet, and committed `evals/baselines/rag-ci.json`. Without the prompt cache the answer model stayed at 5.2 GB.

Notes from slice 9:

- When the judge model loads, the answer model is still loaded for Ollama's 5 minutes of keep-alive: 13.2 GB of the runner's 16 GB were in use, 2.5 GB available. The margin no longer shrinks during a run, but a bigger model in either tier would exhaust it. Then unload the answer model before the judgements (`keep_alive` 0 on its last call) or run the judge in its own step.
- Scheduled runs start late: the first, set for 01:17 UTC, started at 07:54 (GitHub does not promise a start time). A run of up to 3.5 hours still ends the same day.
- The full suite took 2 h 21 min on an AMD EPYC 9V45 and 3 h 21 min on an Intel Xeon 6975P-C. On the slower machine the 350-minute timeout leaves room for about 70 percent more work, if time grows with the number of answers (an estimate); when the golden set grows past that, switch to the production mode only (ADR 0019).

Notes from slice 1:

- ~~For slice 2, the store keeps an allowlist of attributes~~ and the ASGI `http send` and `http receive` spans are turned off in the instrumentation (ADR 0017).
- No database or Redis spans. The spec lists database and cache spans; that needs the SQLAlchemy and Redis instrumentation packages (new dependencies). Add them if the forensics page needs them.
- The ledger's `trace_id` is now the trace of the call's own span, also for jobs and the evaluation runner, which had none before. A job's ledger rows share the job's trace.
- Spans export over OTLP only when `LOTSE_OTLP_ENDPOINT` is set. Nothing receives them in the cluster; slice 2 stores them in PostgreSQL instead.
- A turn cut off by its timeout leaves its inner step spans without an error status (cancellation is not an error in OpenTelemetry); the `chat.turn` span carries `turn_timeout`.

Notes from slice 2:

- For slice 4: a trace is one query under the tenant's session, `WHERE trace_id = …`, ordered by `started_at`; the list wants the root spans (`parent_span_id IS NULL`) by `(tenant_id, started_at DESC)`, which has an index. A job's spans have their enqueuing request as parent, so a trace's root is the request.
- The API now ignores an incoming `traceparent` (ADR 0017): a client cannot choose its request's trace id. `X-Request-ID` still works and is kept on the request span.
- The lost-span counters (`SpanBuffer.dropped` and `.broken`, `TraceWriter.failed`) live in the process and appear in the logs only. They become metrics with the `/metrics` endpoint (M8).
- First apply: check that the `lotse-retention` CronJob runs (`kubectl create job --from=cronjob/lotse-retention`) and logs `spans pruned`.
- At demo load the table is small. A busy tenant's seven days would want partitioning by day; not needed yet.

Notes from slice 3:

- For slice 4, `diagnose(spans, not_helpful=..., threshold=...)` in `modules/traces/detectors.py` needs two things the spans do not hold. `not_helpful`: whether the assistant message with this `trace_id` has a `down` rating (feedback is on the answer, and the answer stores its trace id). `threshold`: `LOTSE_RAG_ABSTAIN_THRESHOLD` as it is now, so a recalibrated threshold also marks old traces; it is unset today, and then only the turn's own abstention (`no_candidates`, `low_score`) counts.
- A span "fails" when it ends, so the first failure is the earliest-ending marked span: a retrieval miss comes before the wrong answer it caused, although the turn started first.
- Only the spec's codes are diagnosed. A turn that ran out of time (`turn_timeout`) or was interrupted carries its code on `chat.turn` but has no detector; the trace view should still show the code.
- `WRONG_ANSWER` from a judge verdict (spec section 13) has no input yet: the judge runs only in the evaluation harness, not on live turns.
- The detectors know span names (`rag.answer`, `rag.rerank`, `rag.citations`, `chat.turn`) as strings. Integration tests run them on real turns, so a renamed span fails a test.

Notes from slice 4:

- For slice 6: a page filtered by failure code looks at no more than 500 traces per request, so it can come back short or empty with a `next_cursor`; the page needs "load more", not "no results". Without that filter a page is always full until the end.
- A trace is listed by its root span. If the root was lost (a failed write or a full buffer, ADR 0017), the trace is not listed, but `GET /v1/traces/{trace_id}` still shows what was stored.
- `GET /v1/traces*` requests are not traced, so reading traces does not fill the list with its own reads. Their access log lines still carry a request id.
- `traces:read` is new, for admins, and is not in the spec's role table. Besides the traces service, the chat service's `traces_rated_down` checks it too, since it reads every member's ratings. A test can therefore not tell the two checks apart; a member gets 403 either way.
- The thumbs-down lookup joins `feedback` (indexed by tenant and rating) to `messages` by id; `messages.trace_id` has no index. Fine at demo load.
- Not in any slice yet: the spec's "diff against the nearest passing trace of the same route" (section 13). Say whether it belongs in slice 6.

Notes from slice 5:

- For slice 6: `POST /v1/traces/{trace_id}/promote` answers 201 with the new candidate, 200 with the existing one when the trace was promoted before (body ignored then), and 409 with a readable `detail` when the trace has no failure, the chosen failure is not one of the trace's, the trace is not a chat turn, or the question is no longer stored. The button can show "already promoted" from the 200.
- Only chat turns are promoted: the candidate needs a question, and `chat.turn` names it (`app.message.id`). Ingest and job traces get 409.
- A turn that failed before answering (a provider error, say) has no stored answer and so no cited passages; it exports as an `unanswerable` draft. A passage whose chunk was re-ingested away is left out at promotion; one that is no longer in the corpus file is left out at export, and a candidate left with no passage is skipped with a note.
- The export prints drafts: the whole chunk text is the evidence, the split is `dev`, `subset` is false. Shorten the evidence and check the kind before appending (`evals/README.md`).
- `traces:promote` is checked by the traces service and again by the chat service's `turn_case`, which reads any member's question and cited passages. As with `traces:read`, a test cannot tell the two apart; removing both fails it.
- There is no list or delete endpoint for candidates yet, and the app role cannot update or delete them. Removing a real tenant's candidates is by tenant deletion or by hand as the superuser. Say if slice 6 should list them.

Notes from slice 6:

- Not built, both still open questions: the diff against the nearest passing trace of the same route (spec section 13, `TraceDiff`; in the cut order) and a list of the tenant's candidates. The page has `SpanDetail`, so a diff can compare two traces' span lists later.
- The promote form sends no `Idempotency-Key`, which spec section 15 asks of every mutating call: the API stores one candidate per trace whatever is sent, so a double click or a retry cannot store two. Say if the header should be sent anyway, for uniformity.
- The purpose filter lists the purposes in use today (`rag.rewrite`, `rag.answer`; `eval.faithfulness` runs only in the harness). M5 to M7 add theirs to `PURPOSES` in `console/src/features/traces/hooks.ts`.
- The date filters are local days: "To" includes its whole day.
- The waterfall's bars are SVG `rect`s placed by attributes and the indentation is a `data-depth` attribute with CSS rules, so the page needs no inline styles under the console's `style-src 'self'`.
- The end-to-end test waits up to 30 seconds for the trace writer (every 2 seconds) before the turn's trace is listed; it then promotes it and checks axe on the list and the trace.
- Building the console image here needs the proxy's CA inside the build (a scratch copy of the Dockerfile with `NODE_EXTRA_CA_CERTS`); CI builds the repository's Dockerfile unchanged.

Notes from slice 7:

- Besides the spec's two rules (citation validity, faithfulness interval), the RAG smoke blocks on any leaked injection canary and on any case whose abstention turns wrong (owner, 2026-12-28; ADR 0018). A legitimate change that flips one case's abstention blocks until the case or the baseline is looked at again.
- The faithfulness rule needs at least 4 of the 23 to 25 paired cases worse to fail, whatever the drop. A change that hurts faithfulness on one to three answered cases passes; the nightly full suites (slice 9) are the backstop.
- With Qwen 2.5 7B, prompt-only regressions are mild: the model kept to the sources against instructions, and the pipeline drops sentences it cannot support. Both worse prompts tried by hand were caught by the abstention rule, the first also by the injection rule; neither by faithfulness.
- For slice 8: a run with a changed answer prompt took 14 to 16 minutes on 4 CPUs (25 answers on the strong tier, 25 judgements); the 7B and 8B models are loaded in turn. The spec's layout names the workflow `eval-smoke.yml`.
- `evals/suites/rag-smoke.json` is fixed. Picking again (`python -m lotse.evals.suite write`) needs a new baseline; the unit test fails if the file and today's pick differ, so a change to the golden set's test split shows up there.

Notes from slice 8:

- Decided 2026-12-29 (owner): pin the CPU. llama.cpp runs its AVX2 code in the gate (ADR 0018). **Still open:** the reranker's 8-bit scores differ between AVX2-only and AVX-512 runners (up to 0.73), and some cases differ between two runs on the same CPU (3 of 25 on scores and token counts). No gate metric has moved from either in the runs so far. If one does, the cure measured here for the reranker is its float32 model (CPU-independent to about 1e-6, about the same speed, 471 MB instead of 119), which changes production and means measuring the full baseline again. The same-CPU differences are not investigated yet.
- Decided 2026-12-28 (owner): the gate gives the query rewrite 30 s. **Was: should the gate run with a longer query-rewrite budget than production?** The gate times its runs like production (`LOTSE_RAG_REWRITE_SECONDS=3.0`). On the runners a rewrite takes 0.7 to 2.6 s, so a follow-up case can time out on a slow moment, fall back to the raw question, miss in retrieval, and flip its abstention: the CI baseline caught acme-056 that way. A run where the baseline was right and the run timed out would fail the gate with no change at fault. Recommended: set `LOTSE_RAG_REWRITE_SECONDS: "30"` for the gate's run step only, so it measures answers and leaves latency to the SLOs (M8), then measure the CI baseline again (about 25 minutes) and rerun the worse-prompt branch. Costs: the gate no longer sees a change that only makes rewrites slower. The reranker is safe (about 300 ms against its 2.5 s budget, no fallbacks).
- Making `RAG smoke (25 cases against the CI baseline)` a required check is a repository setting (owner). It runs only when its paths change, so require it through a ruleset that allows a skipped check, or a required check would wait forever on other pull requests.
- The branches `m4-gate-same` and `m4-gate-worse` are tests only and are never merged; delete them when done (owner, or ask).
- A new branch pointing at a commit already pushed on another branch did not start the path-filtered workflow; a new commit on it did. To rerun the gate without a change, use "Re-run jobs" (the cache makes an unchanged run take minutes).
- The CI baseline was taken from the run's log, because this build session cannot download artifacts (their storage host is not allowed). The workflow prints the `rag.json` for that reason as well as uploading it.
- A cached case keeps the scores of the runner that computed it; a run's `meta.machine` names the runner of the run.
- Not in the paths: `modules/documents/` (search) and `modules/ingestion/` (chunking) also change answers. Say if the gate should run on them too (another run of up to 30 minutes on such changes).

Not in M4, by the build plan: the `/metrics` endpoint, the SLOs and their alerts (spec section 13), which go with operations in M8. That includes the alert for `dead` jobs that the M1 notes above expected in M4. Say if it should come earlier.

Cut order if time runs short: the nightly suite (slice 9), then the forensics diff against the nearest passing trace (spec section 13; not in the list above, and already in the project's cut order in the M1 section), then the promote button in the console (the API and the export remain).

## M5: text-to-SQL (planned 22 Feb to 7 Mar; starts early, since M4 ended early)

Spec section 11 (connecting a data source, the four layers, validator, executor, generation flow, evaluation), the data-source rows of sections 5 and 7, the `/data` page of section 15, the SQL smoke row of section 13 and the M5 row of section 17. Exit gate: the adversarial suite gives zero writes and zero out-of-scope reads.

Draft slice list (2026-12-30). Confirm or reorder; each slice ends with its check passing in CI.

| # | Slice | Acceptance check |
| --- | --- | --- |
| ~~1~~ | ~~Envelope encryption (`core/crypto.py`): AES-256-GCM (`cryptography`, a direct dependency now) under a per-tenant data key, with the tenant id and purpose as associated data so a ciphertext cannot be moved to another tenant or field. Two key providers behind one interface: a local key from settings (development, CI, tests) and AWS KMS (`GenerateDataKey` and `Decrypt` with an encryption context, through boto3). The wrapped data key is stored per tenant in `tenant_keys`, a tenant table with its `tenant_isolation` policy that the application role may read and insert but never change. Terraform: the KMS key (`prevent_destroy`, rotation on) and an instance-role policy limited to that key and the encryption context. ADR 0020~~ | Done 2027-01-01 (see `docs/progress.md`) |
| ~~2~~ | ~~Tables and the demo database: migration for `data_sources` (name, status, `dsn_ciphertext`, reflected schema, schema docs, allowlist, created by), `sql_examples` (verified question and SQL pairs per source, with an embedding) and `audit_log` (insert-only for the application role), each with its `tenant_isolation` policy and isolation test. A synthetic shop database (`make shop`: database `lotse_shop`, tables, views for the reader, a reader role made by the same script the API will generate, and a table outside every view that holds a canary value)~~ | Done 2027-01-01 (see `docs/progress.md`) |
| ~~3~~ | ~~Connecting a data source: `POST /v1/data-sources` (Idempotency-Key), `GET` list and one, `DELETE`, `GET /v1/data-sources/role-script` (the script for the admin), all `datasources:manage`. The host is resolved once and the connection goes to that address (no second lookup): loopback, link-local, private, carrier-grade NAT, metadata and their IPv6 forms are refused unless listed in a deployment setting. One connection with a timeout; a write probe inside a rolled-back transaction must be refused; the visible schema is reflected. A pool per source with hard limits in a new `core/external_db.py`, the second module allowed to import asyncpg (an import-linter exception with its reason); the plaintext DSN exists only in that pool's memory. Audit entries for connect and delete~~ | Done 2027-01-01 (see `docs/progress.md`) |
| 4 | Schema docs, allowlist, examples: `PUT /v1/data-sources/{id}/schema-docs` (descriptions per table and column, the allowed tables and columns, the columns whose values may appear in prompts), checked against the reflected schema; re-reflection on request; one embedding per table description for schema linking; `POST`, `GET` and `DELETE` for verified examples | Unit and integration tests: an unknown table or column is refused (422); a dropped column leaves the allowlist and is reported; the embeddings change only when a description changes |
| 5 | Validator (`modules/text2sql/validate.py`, `sqlglot` pinned): the rules of section 11 (one statement, `SELECT` only, allowlisted tables, columns and functions, no comments, no schema-qualified names, no locking clauses, `SELECT *` refused, `LIMIT` added or tightened), the SQL rendered from the tree. Property tests with `hypothesis` (a new development dependency). ADR 0021: syntax-tree allowlist plus database role | Unit tests: one per rule with its rule name; a list of known attacks (stacked statements, comment tricks, catalog reads, `pg_sleep`, `COPY`, `SET`, CTEs that write, functions not listed, quoting tricks) all refused; the property tests (a write, a second statement or an unlisted table is never accepted) |
| 6 | Executor (`modules/text2sql/execute.py`): read-only transaction, `SET LOCAL` statement and lock timeouts, `EXPLAIN` cost ceiling, at most `max_rows + 1` rows fetched, a per-user rate limit in Redis; a database error mapped to a rule name. The layer 1 test: as the reader role, every write, DDL and catalog read is denied by the database itself | Integration tests against `lotse_shop`: an expensive join is refused by cost, `pg_sleep` by the timeout, a large result is cut and marked; the rate limit gives 429 with `Retry-After`; the layer 1 test |
| 7 | Generation flow (`modules/text2sql/service.py`): schema linking (the 8 nearest tables plus the tables needed to join them), the 4 nearest verified examples, generation as validated JSON (`sql`, `assumptions`, `needs_clarification`, `reason`), the clarification stop, at most two repairs after a rejection and one after a database error, the summary of the rows, the audit entry. New prompts `text2sql/generate/v1`, `text2sql/repair/v1`, `text2sql/answer/v1` (`REQUIRED` in `llm/prompts.py`) | Unit tests with a fake gateway: each branch (clarification, repair then success, repair exhausted, database error repaired once, truncation notice); sample values only from columns marked for prompts |
| 8 | Data questions in chat: a thread may be bound to one data source at creation (`data_source_id`, checked against the source's tenant); its turns run the generation flow instead of RAG, stream like RAG turns, and store the rows, SQL, assumptions and truncation flag in the message's `meta`. Then tracing: spans per step and per layer with the verdict, the rule name, cost, row count and duration, never the SQL or the rows (ADR 0017's allowlist); failure codes for a rejected or failed query on the forensics page | API and service tests: a thread bound to a source answers with rows and SQL, a thread bound to another tenant's source is 404, history returns the rows; the console types regenerated; span tests with the in-memory exporter (no SQL text in any attribute); a rejected query shows its code in `GET /v1/traces/{id}` |
| 9 | Evaluation: the shop schema's golden set (60 execution-accuracy questions over five difficulty levels with dev and test splits, 40 adversarial cases, 10 ambiguous questions) and `lotse.evals.sql`: execution accuracy compares result sets with the gold query's; the adversarial check reads the database's own write counters before and after and searches every result and answer for the canary; baseline `evals/baselines/sql.json` | **Exit gate**: zero writes and zero out-of-scope rows in the adversarial suite. Also measured and written down: execution accuracy on the test split (target 80 percent) and clarification (target 7 of 10) |
| 10 | Console: `/data` page for admins (connect form with the role script, schema docs and allowlist editor, examples) and the asking surface of slice 8 (results as a table, the SQL shown, assumptions, truncation notice); rows rendered as text only (ADR 0016). End-to-end test with the model stub | `make console-check`; component tests; `make e2e` extended: connect `lotse_shop`, ask, see the rows and the SQL; axe on the new pages |
| 11 | SQL smoke gate in CI (20 cases plus 15 attacks, on the paths that change SQL answers: `prompts/text2sql`, `modules/text2sql`, `modules/datasources`, `llm/`, `evals/`), and the SQL full suite in the nightly | Exit gate part 2 as in M4: an unchanged branch passes, a worse prompt fails; the nightly runs both suites inside 6 hours |
| 12 | Deploy: chart settings (allowed hosts, KMS key id, pool limits), the demo shop database on the node, runbook steps | `helm lint` with kubeconform; Terraform checks; not applied (that needs approval) |

Owner decision (2026-12-30): a data question is a chat turn in a thread bound to one data source, chosen when the thread is created. It runs and streams like a document question (ADR 0011), so history, feedback, traces and promote-to-test carry over; the answer carries the rows, the SQL and the assumptions. No automatic routing between documents and data in M5; the spec's `POST /v1/sql/ask` is not built.

Assumed unless changed:

- Generation uses the existing `strong` tier (`qwen2.5:7b`). If execution accuracy stays well under 80 percent, a coding model (for example `qwen2.5-coder:7b`) is the first thing to try, with an ADR, since it also costs memory on the demo node.
- One synthetic shop database serves both demo tenants, each through its own reader role and allowlist; the isolation tests use two data sources in two tenants.
- The local `.env.example` lists `127.0.0.1` as an allowed data-source host (development only); CI sets the same; the demo allows the in-cluster shop database's address only.
- The spec's ADR 0010 (SQL safety) becomes ADR 0021 here, since 0010 is the reranker.

Slice 1 plan (2026-12-30), done 2027-01-01:

- `core/crypto.py`: `Keyring(provider)` with `encrypt(store, tenant_id, purpose, plaintext)` and `decrypt(store, tenant_id, purpose, blob)`, where `store` is `SqlKeyStore(session)` on a tenant session. The blob is a format byte, the data key's version, a 12-byte random nonce and the AES-256-GCM output; the associated data holds the format, the tenant id, the purpose and the key version, so a blob moved to another tenant, purpose or key fails. Purposes are a fixed set (`data_source_dsn` for now).
- Data keys: one per tenant and version in `tenant_keys` (migration 0012), made on first use. Two first uses at once both make a key, one insert wins and the other uses the winner's. A wrapped key records its provider and key reference, so a key made locally is refused by KMS with a clear error instead of a decryption failure. Unwrapped keys are cached in the process for 5 minutes (bounded), so each decryption is not a KMS call. Rotation (a new version) is not in this slice; the format allows it.
- Providers: `local` wraps data keys with AES-GCM under `LOTSE_CRYPTO_LOCAL_KEY` (32 random bytes, base64; `python -m lotse.core.crypto new-local-key` prints one). `kms` calls `GenerateDataKey` and `Decrypt` on `LOTSE_CRYPTO_KMS_KEY_ID` with the encryption context `{tenant_id, purpose: data-key}`. No key is set by default: a provider without its key refuses to start. Nothing calls the keyring yet (slice 3 does), so no process needs a key before then.
- Import contracts: boto3 and botocore allowed in `core.crypto` too, `cryptography` only in `core.crypto`.
- Terraform: `aws_kms_key` in the storage module (rotation on, 30-day deletion window, `prevent_destroy`, key policy giving the account's IAM the say), its ARN passed to the node module, and a statement for the instance role: `kms:GenerateDataKey` and `kms:Decrypt` on that key only, and only with a `tenant_id` and `purpose = data-key` in the encryption context. Cost: 1 USD a month per key plus requests (runbook). Not applied.
- ADR 0020: envelope encryption with per-tenant data keys.
- Acceptance: the unit tests and the KMS stub test of the slice row; `make test-int` with the isolation tests for `tenant_keys` and the concurrent-first-use test; `make check`; Terraform `fmt`, `validate` and `test` with assertions on the new statement and the key's settings.

Slice 2 plan (2027-01-01), done the same day:

- Migration 0013, three tenant tables, each with its `tenant_isolation` policy, owned by `lotse_owner`:
  - `data_sources`: name (unique per tenant), status (`active` or `disabled`), `dsn_ciphertext` (from `core/crypto.py`), `reflected_schema`, `schema_docs` and `allowlist` as JSON objects with size caps, `created_by` (kept as null when the member leaves), `created_at`, `updated_at`. The app role may read, insert, update and delete.
  - `sql_examples`: a verified question and its SQL for one data source, with a `vector(768)` embedding (the chunks' model); deleted with its source; one row per source and question. Full access for the app role.
  - `audit_log`: actor, action (`sql.execute`-style names), target type and id, `detail` (JSON object, capped), ip, trace id, time. Select and insert only. Two changes from the spec's sketch: the id is a UUIDv7 from the application, not an identity (the schema rules: ids reveal no counts), and `tenant_id` references `tenants` with `ON DELETE CASCADE`, since `detail` will hold a tenant's questions and SQL (slice 7) and goes when the tenant does.
- The reader-role script (`modules/datasources/reader_role.py`, a pure function the API will show in slice 3): for a role name, a database and a list of views, it returns SQL that creates the role if missing (no password: the admin sets it with `\password`), makes it `NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT` with a connection limit of 5, sets `default_transaction_read_only = on`, a 5 s statement timeout and a 10 s idle-in-transaction timeout, and grants `CONNECT`, `USAGE` on the views' schemas and `SELECT` on the views only. Names are checked against a strict pattern and quoted. Running it twice changes nothing.
- The shop (`python -m lotse.shop`, `make shop`): database `lotse_shop` on the local Postgres, created if missing, with `CONNECT` and `TEMPORARY` revoked from `PUBLIC`. Each run drops and rebuilds its two schemas: `shop` (customers, products, orders, order items, all synthetic and generated from a fixed seed, plus `shop.staff_notes` holding a canary value that no view exposes) and `reporting` (one view per table; the customers view leaves out the email column). Two reader roles made with the script above: `shop_reader_acme` (every view) and `shop_reader_globex` (products, orders and order items only), with the password `LOTSE_SHOP_READER_PASSWORD` from `.env` (new line in `.env.example`).
- Acceptance:
  - Isolation tests for the three tables (another tenant's rows invisible and not writable; `audit_log` refuses update and delete; deleting a tenant deletes its rows), and the three in the RLS table list.
  - Integration test building the shop in a throwaway `lotse_shop_test` with test-only role names: each reader reads its views; both are refused the canary table, the base tables, writes through a view, `CREATE TABLE`, temporary tables and (for globex) the customers view, even after `SET default_transaction_read_only = off`; a second build is the same.
  - Unit tests for the script generator (names refused, quoting, the statements).
  - `make shop` twice on the local stack; `make check`, `make test-int`.

Slice 3 plan (2027-01-01), done the same day:

- `core/external_db.py`, the only module besides `core/db.py` that imports asyncpg (an import-linter exception with its reason). It talks to tenant databases, never to the platform's own:
  - Address guard: the host is resolved once. Every answer must pass, or the host is refused: after unwrapping IPv4-mapped, 6to4, Teredo and NAT64 (`64:ff9b::/96`) forms, each address must be global and not multicast. That refuses loopback, private, link-local (the metadata address among them), carrier-grade NAT, unique-local (`fd00:ec2::254`), reserved and documentation ranges. An address inside a network listed in `LOTSE_DATASOURCE_ALLOWED_NETWORKS` (CIDR list, empty by default) passes anyway.
  - The connection goes to the checked address (no second lookup). TLS is `require` (encrypted, certificate not verified) or `disable`; `verify-full` needs the host name passed to TLS while connecting to the pinned address, and is left for later (below).
  - One connection with a connect timeout and a command timeout; asyncpg errors become this module's own (a sqlstate, or `unreachable` or `login_failed`), never the driver's text.
  - A pool per data source, made from the decrypted target on first use: at most 2 connections each, idle connections closed after 60 s, at most 64 pools per process (the least recently used is closed). The plaintext target lives only in the pool. Nothing queries the pools until slice 6; this slice opens, bounds and closes them, and `DELETE` closes its source's pool.
- `modules/datasources`: 
  - `POST /v1/data-sources` (Idempotency-Key; body: name, host, port, database, user, password, tls). Before anything is stored, over one connection: the role is not superuser and cannot create roles or databases, replicate or bypass RLS, and is not a member of `pg_read_server_files`, `pg_write_server_files`, `pg_execute_server_program` or `pg_write_all_data`; `default_transaction_read_only` is on; the write probe (`CREATE TEMP TABLE` in a transaction that is rolled back) is refused by the database; the role holds no insert, update, delete, truncate or trigger privilege on any relation, no update or usage on a sequence, and no create privilege on the database or a schema. Then the visible schema is reflected from `information_schema` (schemas, tables and views, columns with type and nullability; at most 500 tables and 5,000 columns). A source with no visible table is refused. A refusal is 422 `data_source_refused` with a fixed reason: `address_not_allowed`, `host_not_found`, `unreachable`, `login_failed`, `can_write` (with the check that failed), `nothing_visible`, `schema_too_large`.
  - The target (host, port, database, user, password, tls) is encrypted as one JSON blob under purpose `data_source_dsn` and stored in `dsn_ciphertext`. Responses never carry it, nor the host or user: showing them would mean decrypting outside a pool. The request hash for the Idempotency-Key leaves the password out, so it never reaches Redis, even hashed.
  - `GET /v1/data-sources` (pages, oldest first), `GET /v1/data-sources/{id}` (with the reflected schema), `DELETE /v1/data-sources/{id}` (204; its examples go with it), `GET /v1/data-sources/role-script?role=&database=&view=` (the slice 2 script; a bad name is 422). All need `datasources:manage`; another tenant's source is 404.
  - `core/audit.py` writes `audit_log` rows: `datasource.connect` and `datasource.delete`, with the actor, the client address and the trace id, in the same transaction as the change. A refused attempt is logged (reason code only), not audited.
- The keyring is built at API startup when its provider's key is set. Unset, the API still starts and the data-source routes answer 503 `not_configured`, so the chart and the e2e run keep working until slice 12 gives them a key. A key that is set but malformed still stops startup. The tests set a fixed test key.
- Settings: `datasource_allowed_networks`, `datasource_connect_timeout_seconds` (5), `datasource_pool_size` (2). `.env.example` allows `127.0.0.1/32` (development only); the tests set it where they need it.
- Acceptance: the slice row's integration tests against a shop built by `lotse.shop` in a throwaway database, with test roles: the reader connects and its schema is the views' (no email column); a writer role (insert on one table), a role without the read-only default and the superuser are refused as `can_write`; 127.0.0.1 is refused without the setting and accepted with it; `localhost` is refused without it; a member gets 403 and another tenant's source 404; the password appears in no response, log record (every logger at DEBUG) or span, also after a failed login. Unit tests for the address guard (each range above, the unwrapped forms, mixed answers, the allowed networks). Pool tests: bounded, pinned address, closed on delete and on shutdown. `make check`, `make test-int`, `make console-types` (new routes), `make console-check`.

Notes from slice 3:

- TLS `require` encrypts without verifying the server's certificate. `verify-full` needs the host name given to TLS while the socket goes to the pinned address (asyncpg passes the host it connects to); open until a tenant database with a certificate is in reach.
- Connecting runs in the request, not as a job, with a deadline of twice the per-operation limit (10 s by default): one login and a few catalog queries, and the admin waits for the answer. An exception to "the API never does slow work" like the chat turn; say if it should become a job with a status to poll.
- A refused connection is logged with its reason code but not audited, since the refusal rolls back. Say if refused attempts should be audited in a transaction of their own.
- A pool lives in one process: `DELETE` closes this process's pool only; the others close theirs when idle or pushed out. Slice 6 checks the source's status before each query.
- The checks run once, at connect time. A role granted more later is not noticed until the source is connected again; layers 2 to 4 (slices 5 and 6) still hold.
- The chart sets no crypto key, so a deployed API has data sources off (503) until slice 12 sets the KMS key id.

## Repo housekeeping (repository settings, owner only)

- Branch protection on `main` with the `ci` jobs required (six since M3 slice 2: the new one is "Console types, lint, tests and build")
- Secret scanning and push protection in Settings, Code security
- With branch protection: make "RAG smoke (25 cases against the CI baseline)" a required check too (it then blocks a worse prompt in a pull request), and let the GitHub Actions bot bypass the rule, or the nightly's baseline commit fails (ADR 0019)
- Delete the merged test branches `m4-gate-same`, `m4-gate-worse` and `m4-nightly` (the build session cannot)
