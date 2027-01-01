# What broke

Problems hit and how they were fixed. Newest first.

## 2027-01-01 · M5 slice 3

**A privilege check failed on rows it was meant to skip.** `has_sequence_privilege(c.oid, ...)` with `c.relkind = 'S'` in the same `WHERE` raised 42809 ("not a sequence") as the reader role: PostgreSQL does not promise to test the relkind first. Fix: the call sits in `CASE WHEN c.relkind = 'S' THEN ... ELSE false END`, which does fix the order.

## 2026-12-29 · M4 slice 9

**The first nightly run lost its runner at the start of the judgements.** All 640 answers were done after 2 h 6 min; 14 s later the step got SIGTERM and GitHub reported "The runner has received a shutdown signal" and "lost communication with the server". Disk was not it (107 GB free), and a local check with freshly loaded models showed about 9 GB in use, so I first took it for a reclaimed runner. A second run, with a line of memory and disk every 10 minutes in the log, showed otherwise: the answer model's `llama-server` grew from 5.7 to 8.2 GB over the answers, and when the judge model loaded beside it, 13.8 GB of the 16 GB were in use and 2.2 GB available (no swap). The growth is llama-server's prompt cache, which keeps up to 8 GiB of earlier prompts per model by default (`--cache-ram`); reproduced locally at about 290 MB per 5k-token prompt. With `LLAMA_ARG_CACHE_RAM=0` the server stayed at 5.27 GB over the same prompts. The shared setup action now sets it, so the gate is covered too (a fresh gate run answers 25 cases before the judge loads). The second run got through that moment with 2.2 GB to spare; that the first ran out of memory there is inferred from it, not seen.

## 2026-12-28 · M4 slice 8

**The artifact with the CI run's scores could not be downloaded here.** GitHub redirects artifact downloads to a storage host that this build session's network does not allow. Job logs are allowed, so the workflow also prints the run's `rag.json` in a collapsed log group, and the CI baseline was taken from there.

**The same tree gave different answers on two runs of the same runner type.** acme-056's query rewrite took over its 3.0 s budget on one runner and fell back to the raw follow-up question, which retrieval missed; on the other it took 0.7 s. Not a model or index difference: three local runs with empty caches matched. Open: whether the gate should run with a longer rewrite budget (`docs/pending.md`).

**The 30 s budget fixed the timeout but not the flip.** On a runner with an AMD EPYC 9V45 (the baseline's has an EPYC 7763) the 3B model wrote a different rewrite for acme-056, the pipeline rejected it as unusable, and the gate failed an unchanged branch. GitHub's standard runners are not one CPU model: three appeared in eight runs. Open in `docs/pending.md`.

**Pinning llama.cpp left the reranker.** llama.cpp has no setting for its CPU variant (it loads the best-scoring `libggml-cpu-*.so`), so the gate deletes all but the AVX2 one. ONNX Runtime has neither a setting nor separate files, and its 8-bit reranker gives AVX2-only and AVX-512 CPUs different scores. QEMU user mode (`qemu-x86_64 -cpu EPYC-Milan`) reproduced the 7763's numbers here, which made the reranker testable without that runner.

**actionlint was given a wrong path once,** so a workflow commit was pushed before its lint ran. It passed when run afterwards.

## 2026-12-28 · M4 slice 7

**A deliberately worse prompt passed the regression comparison.** The acceptance check expected it to fail. Two causes: the rule's interval keeps its upper end at zero until four of the 25 cases are worse, and the worse answers fell where the rule does not look, on unanswerable cases the baseline abstained on (no faithfulness to pair) and on an injection canary (reported only). The 7B answer model also kept to the sources when told not to, so faithfulness barely moved. Fix (owner's choice): per-case rules for injected canaries and for abstention turning wrong; both runs then fail and the unchanged one passes. The check was not loosened, and no prompt was tuned until it failed.

**The Ollama container could not pull a model after a restart.** It had been created with the sandbox proxy's address of an earlier session, which changes between sessions. Recreated it with the same image, volume and flags and the current `HTTPS_PROXY`; the models already in the volume stayed. The judge model (`llama3.1:8b`) was not in the volume and was pulled again.

## 2026-12-28 · M4 slice 6

**Building the console image failed with "npm error Exit handler never called!".** The message blames npm itself, but the cause was the sandbox's TLS-re-signing proxy, as in the M3 slice 6 entry below: the build was run with the committed Dockerfile instead of the scratch copy that adds the proxy's certificate. With the scratch copy it built. CI is not affected.

## 2026-12-28 · M4 slice 5

**Two schemas named `PassageOut` broke the console's types.** The candidate's passage schema in `modules/traces/schemas.py` took the name of the documents module's `PassageOut`. FastAPI then gives both long names made from their module paths in the OpenAPI document, so `components["schemas"]["PassageOut"]` in `console/src/api/types.ts` no longer existed and the console type check failed. Fix: the new schema is `CandidatePassage`. A schema name must be unique across modules, not only within one.

## 2026-12-27 · M4 slice 3

**A provider error was found twice.** The rule took the origin of a failure code to be a span with the code and no child with it. On a real turn, `rag.answer` sits between the failed `llm.complete` and `chat.turn` without the code: the gateway's own exception is not an `AppError`, so that span records only its type. `chat.turn` then counted as a second origin. Fix: no descendant with the code, not no child. The fixture test caught it, and an integration test on a real failed turn checks it.

## 2026-12-27 · M4 slice 2

**An empty composite propagator crashed every request.** To ignore incoming trace context, `CompositePropagator([])` was set as the global propagator. Its `extract` returns the context it was given, which is `None` from the FastAPI instrumentation, and the instrumentation then failed on `None.get`. Fix: a small propagator (`IgnoreIncoming` in `core/tracing.py`) that returns the current context.

**Retention deleted nothing.** `prune_spans` runs as the owner, and FORCE row-level security applies to it too. A delete policy alone is not enough: a `DELETE … WHERE started_at < …` reads a column, so the rows must also pass a SELECT policy, and for the owner `tenant_isolation` matches none. Fix: an owner-only read policy beside the delete policy. The test that checks the count caught it.

**The last spans were lost at shutdown.** The writer loop runs while its stop event is unset. Once the writer was started at the end of `Resources.start()`, its task first ran when `stop()` awaited it, with the event already set, so the loop never ran and nothing was flushed. Fix: one more flush after the loop. The shutdown test caught it.

**The SDK does not guard span processors.** OpenTelemetry calls `on_start` and `on_end` without a `try`, inside the code that starts or ends the span, so an exception in the buffer would fail that request or job. The buffer catches it, counts it (`SpanBuffer.broken`) and logs the error type; a test checks it.

**kubeconform could not download its schemas (CI, slice 1).** The "Terraform and Helm static checks" job gave up after three attempts to fetch seven schemas from raw.githubusercontent.com. A network problem on the runner, not the manifests: the rerun passed unchanged.

## 2026-12-27 · M4 slice 1

**Tests passed alone and failed together.** Once a real tracer provider is set, the FastAPI instrumentation also opens spans for plain test apps, so a problem body or a ledger row gets a trace id or not depending on which test ran first. Fix: `conftest.py` sets one provider with an in-memory exporter before any test, and the tests assert the exact trace id.

**An import cycle.** `core/errors.py` imports `core/tracing.py` for the trace id in problem bodies, so the span helper, which needs `AppError`, could not live in `core/tracing.py`. Fix: the helpers are in `core/spans.py`.

**Ruff S608 on the migration.** Building the two `claim_job` definitions from one f-string template reads as SQL built from strings. Fix: both definitions written out in full, no interpolation.

**The trace flags are `03`, not `01`.** The SDK sets the W3C "random trace id" flag as well as "sampled". The `jobs.traceparent` check accepts any two hex digits, and the test takes the flags from the span.

## 2026-12-27 · M3 slice 7

**A readiness check swallowed its own failure.** The first draft of `e2e/run.sh` waited for the model stub with `wait_for ... || true`, against a GET the stub does not answer, so the wait could never fail and never succeed. Caught on reading it back. Fix: wait for the stub's port to open, and fail if it does not.

**Vitest would have collected the Playwright tests.** Its default pattern matches `*.spec.ts`, so `e2e/exit-gate.spec.ts` would have run in jsdom without a browser. Fix: Vitest looks in `src/` only.

**Playwright's pinned version and the browser here differ.** `@playwright/test` 1.66 expects its own Chromium build, and this machine has the one for 1.63. Fix: `E2E_CHROMIUM` points the tests at an existing browser; CI installs the matching one.

## 2026-12-26 · M3 slice 6

**The image check hung instead of failing.** It started the image with a CSP-changing `LOTSE_CONNECT_SRC` and waited for the container to exit. When a broken build accepted the value, nginx started and kept running, and the check waited for ever. Found by the broken build meant to catch exactly that. Fix: start the container detached and require it to have exited with status 1 within 10 s.

**A read-only root would have served nginx's stock page.** The base image fills its templates into `/etc/nginx/conf.d` and skips that step when the directory is not writable, leaving the stock `default.conf` on port 8080. The image now deletes the stock server and pages, so without the writable volume the container fails to start (checked).

**The image build could not reach npm here.** This sandbox's proxy re-signs TLS; the build used a scratch copy of the Dockerfile with the proxy's certificate (`NODE_EXTRA_CA_CERTS`), as for the API image. The committed Dockerfile needs nothing of the kind on GitHub's runners.

**A by-hand script skipped the login form.** Playwright's `isVisible` does not wait (its timeout is ignored), so right after "Sign in" the form was not there yet. Fix in the script: wait for either the form or the signed-in page.

## 2026-12-26 · M3 slice 5

**History could not place citations per sentence.** Citations index sentences, but a stored answer keeps only the joined text, and sentences contain spaces, so the console cannot split it back. Found while planning the page, not by a test. Fix: the turn records where each sentence ends (`meta.sentence_ends`) and `MessageOut.sentences` returns them; older answers fall back to one block.

**A new chat lost its answer.** The page cancelled a running turn whenever its thread differed from the route's. React Router applies `navigate` as a transition, so for one render the new chat's turn was already running while the route still said `/chat`, and the turn was cancelled at once. Found by a component test. Fix: the page stops following a turn only when the route's thread changes (`keepOnly` in `useTurn`), not on every render where the two differ.

**`controller.error()` drops what was not read yet.** Two test streams that failed after some frames lost those frames, so the resume asked for an earlier event than the test expected: a stream fills its queue ahead of the reader, and an error discards the queue (Streams spec). The runner was right; the test streams now produce only when read (`highWaterMark: 0`).

**A fake that stored the answer by hand raced the stream.** Tests called `finish()` to put the answer in history, but streams without a gate had already sent `done` and refreshed history by then. Fix: the fake stores the answer when its stream is about to send `done`, as the API does.

**Matchers that collapse whitespace hid a bug.** `toHaveTextContent` normalises spaces, so a mutant that kept each sentence's leading space (two spaces between sentences) survived. The live-region test now compares the exact text. A second survivor: no Markdown case needed the lookbehind for `_` inside a word (`x_y_`); one does now.

**Substring matches in Playwright.** `getByLabel("Message")` also matched the "Messages" section and `{ name: "Helpful" }` matched "Not helpful"; Testing Library matches whole names by default, Playwright does not. Fix in the by-hand script: `exact: true`.

## 2026-12-26 · M3 slice 4

**A `terraform test` run sees only a module's outputs.** The first CORS assertions in the demo run read `module.storage.aws_s3_bucket_cors_configuration.files` and failed with "Unsupported attribute": from the root, a module is its outputs. Fix: the rule itself is asserted in the storage module's own run (as the bucket's other settings already were), the module outputs `upload_origin`, and the demo runs check that output for both host forms.

**`FormEvent` is deprecated in the React 19 types.** typescript-eslint flagged it ("FormEvent doesn't actually exist"). Fix: `SubmitEvent` for the form handler.

**The console's type check has no Node types.** Tests that hashed with `node:crypto` ran under Vitest but failed `tsc` and lint. Adding `@types/node` to the app for a test was the wrong trade. Fix: fixed SHA-256 values in the tests (FIPS 180-2's `abc` vector and values computed with Python's `hashlib`), which also checks the browser code against an independent implementation.

**A mutant that changed nothing.** The "no next page" mutant added a second `getNextPageParam` before the real one; in an object literal the later key wins, so it survived without testing anything. Rerun on the real key: killed.

**oidc-client-ts keeps tokens in web storage by default.** Its user store defaults to `sessionStorage` and its state store to `localStorage`; the spec wants tokens in memory only. Fix: an in-memory user store and a `sessionStorage` state store (the PKCE verifier has to survive the redirect and is deleted on return), set in `oidcSettings`. A test runs the real library against a mocked Keycloak and fails on either default (both checked by putting the default back).

**The generated types made defaulted request fields required.** openapi-typescript 7 treats any property with a `default` as required (`--default-non-nullable`, on by default), so creating a collection demanded `visibility`. Fix: `--default-non-nullable false`. Response fields with a default (`failure_reason`) are now optional in the types, so code that reads them must allow for a missing value.

**A login return path could point off the site.** The first version accepted any saved path starting with `/`, so `//elsewhere.test` passed; `history.replaceState` throws for another origin, which would have left the login hanging. Fix: resolve the path against the console's origin and keep it only if the origin matches. Found in review; tested with three forms.

## 2026-12-26 · M3 slice 2

**The newest TypeScript could not be used.** npm's latest is 7.1, but typescript-eslint accepts only `<6.1` and openapi-typescript only `^5`. Fix: TypeScript 5.9.3, the newest release both accept.

**MSW 3 renamed the option that refuses unmocked requests.** `server.listen({ onUnhandledRequest: "error" })` failed the type check; MSW 3 calls it `onUnhandledFrame`. Found by `tsc`, checked against the installed type definitions.

**The test for refused requests passed for the wrong reason.** It asserted that `fetch` rejects, but a request that MSW let through also rejects: the test host does not resolve. Both reject with `fetch failed`; only the cause differs. Fix: the test checks that the cause comes from MSW. With the option set to `bypass`, the test now fails.

## 2026-12-26 · demo models slice

**Ollama called ollama.com by itself.** Running the pinned image to test the chart's settings, the server log showed two outbound requests at start: model recommendations and a "cloud cache" of model tags. No tenant data is in them, but a privacy-first deployment should not reach a third party unasked. `OLLAMA_NO_CLOUD=1` (listed by `ollama serve --help`) stops both; checked by the log of a fresh start.

**The build session cannot reach the Ollama registry.** `registry.ollama.ai` is not allowed by this environment's network, so the init container's pull was tested only on the path where the model is already on the volume (copied from the local cache). The first real pull happens on the demo node.

## 2026-12-26 · M2 slice 10

**A settings error printed the values it rejected.** While checking how a provider key reaches settings, a key for a provider missing from `LOTSE_LLM_PROVIDERS` failed validation with `input_value={'api_key': '<the key>'}` in the message. Any invalid setting did the same: a malformed database URL would print its password. The API and worker log that error at startup, so it would have reached the cluster's logs. Fixed with `hide_input_in_errors=True` on `Settings`, `StorageSettings` and `MigrationSettings`. It has to be on the settings class itself: set on the nested `LLMProvider` model alone, the key still showed. A unit test checks that a rejected value is absent from the message.

**Empty `env:` entries in the render.** The first chart change put a blank line in the API's `env` list whenever no key was asked for, because `include ... | nindent` of an empty template still writes its newline. Each optional block is now rendered only when it has content (`with (include ... | trim)`).

## 2026-12-25 · M2, trying the raw question in the answer step

**A cold model timed out the first rewrites of a run.** The first baseline run for `rag/answer/v2` began with the 7B model loaded. Loading the 3B rewrite model took longer than the 3 s budget, so the first nine follow-ups fell back to the raw question, every later rewrite succeeded, and the run compared v2 on other inputs than v1 had. Fix: the harness makes one untimed rewrite before the timed ones (`runner.warm_up`). A cold model is real on the demo node too; it belongs in a latency measurement there, not in a comparison of prompts.

**Cache keys missed one input and held one too many.** A case's record did not name the rewrite it was made from, so a rewrite that changed between runs would have been paired with an old answer. And the rewrite's key held every prompt hash, so changing the answer prompt re-made the rewrites, which let the cold start in. Fix: the record key carries the rewrite's query and fallback; the rewrite key holds only its own inputs (dataset, history turns, budget, tiers, rewrite prompt). A one-off script moved the cached results to the new keys, keeping only records made from the same rewrite as v1's.

## 2026-12-25 · M2 slice 9

**The faithfulness judge rejected sentences that restate their source.** The first baseline gave 0.90 faithfulness. Of the 15 sentences the judge (Llama 3.1 8B) rejected in the production mode, 13 were supported by hand label, several word for word ("The normal pressure is between 1.0 and 2.0 bar when the system is cold"). A replay showed real verdicts, not a parsing slip. Fix: a hand-labelled set of 45 sentences (`evals/datasets/judge/`) and `python -m lotse.evals.judge_check`, which measures agreement. The prompt now asks for the backing quote before each verdict and says that restating and shortening are supported; it was tuned on the dev half only. Judging became a step of its own, cached apart from the answers, so the change re-judged 280 answers in minutes instead of answering them again. The old cache was moved to the new keys by a one-off script, checked by a run that made no model calls.

**Follow-up rewrites would have measured the machine.** Ollama on the 16 GB build machine cannot hold the rewrite, answer, judge and embedding models at once. Interleaved per case, loading the 3B rewrite model took 25 s and evicted the 7B, far past the rewrite's 3 s budget, so every follow-up would have fallen back to the raw question. Fix: the harness makes all rewrites first, once per case (they do not depend on the mode), then the answers, then the judgements. Warm, a rewrite takes 1.1 to 2.3 s.

**Ollama cut prompts at 4,096 tokens.** Its default context is too short for six sources plus a 2,048-token answer budget, and the OpenAI-compatible endpoint cannot raise it per request. Fix: the server runs with `OLLAMA_CONTEXT_LENGTH=8192` (`evals/README.md`).

**Model downloads from Hugging Face were refused.** `ollama pull hf.co/...` goes to `hf.co`, which the build session's network does not allow; `huggingface.co` is the same registry under an allowed name. The Ollama container also kept the proxy port it was started with, so after the worker restarted every pull failed until the container was recreated.

**The bootstrap's random generator failed the linter.** Ruff's S311 flags `random.Random` as unfit for cryptography. A seeded bootstrap is not cryptography, but the rules forbid suppressions, so the bootstrap uses numpy's seeded generator. numpy was already in the lock through onnxruntime; `uv add numpy` declared it, which only added the direct-dependency line.

## 2026-12-24 · M2 slice 8

**The session dependency commits after the response is sent.** In the pinned FastAPI, a dependency with `yield` defaults to the "request" scope: its code after `yield`, here the commit, runs once the response is already sent. A client could get 201 for a row whose commit then failed, and a request sent right after the response could miss the row. Found by a mutant that survived the chat tests. The in-memory test transport waits for the whole app, so the order is invisible to it. A deferred constraint trigger that fails at commit time shows it. Fix: routers declare `db.TenantSession`, which is `Depends(tenant_session, scope="function")`: the chat router at first, the documents router the same day (the tenancy router has no tenant session). The chat POSTs that claim an idempotency key run their own transaction, so a failed commit also frees the key.

**Database errors carried the statement's values.** SQLAlchemy puts a failed statement's parameters into the error text, and errors are logged. With chat, those values are the user's messages. Fix: `hide_parameters=True` on the engine. asyncpg's own message can still quote a value it could not encode, but only a wrong type in our code causes that.

**A mutation cleanup threw away uncommitted work.** To undo a hand-applied mutant in `core/resources.py` I ran `git checkout` on the file. That also reverted the uncommitted wiring in it. It was re-applied from the session's own edits and checked by mypy and the full suite. Fix: mutants go through the script that restores the file it changed. A hand-applied one gets a copy first, and `git checkout` is never the undo.

**A mutation that removed a loop body broke the file, not a test.** Deleting the only line in a `for` block is a syntax error, so pytest failed to collect: an error, not a caught mutant. Fix: such mutants remove the whole loop.

## 2026-12-22 · M2 slice 6

**onnxruntime sends telemetry to Microsoft by default.** onnxruntime 1.32 on Linux bundles Microsoft's 1DS telemetry client. In the image, loading a model printed "Failed to persist telemetry device ID", and strace showed three threads resolving `mobile.events.data.microsoft.com`. The documented `onnxruntime.disable_telemetry_events()` did not stop it. Only `ORT_DISABLE_TELEMETRY=1`, set before the library loads, did: no network system calls at all. On this host, outside the container, nothing was printed or sent, so it only showed in the image. Fix: `lotse.llm` sets the variable before anything imports onnxruntime (only `llm.rerank` may, by import contract), and the image sets it too. A unit test and a CI image step check it; the step runs without the image's variable, so it tests the code path.

**Memory grew from one request to the next.** With onnxruntime's default memory pattern, a second batch of the same 12 pairs took resident memory from 841 to 1,242 MiB, and varied batch shapes kept it growing. Fix: memory pattern off, and pairs run 4 at a time. Over 10 varied requests memory now levels out at 658 MiB, at the same speed. Measured, not assumed: freeing the tokenizer's parse buffers (`malloc_trim`) returned nothing, so its 280 MiB is the model's vocabulary.

**The rerank budget would always have run out.** The first defaults scored every fused hit in 1 s, the spec's 250 ms with room to spare. Measured on the real model: about 0.16 s per 512-token pair on two threads, so 30 chunks take 4 s. Fix: score the first 10 (`LOTSE_RAG_RERANK_CANDIDATES`) within 2.5 s (ADR 0010).

**A mutant survived because of my shell.** Removing the line that sets `ORT_DISABLE_TELEMETRY` passed the tests: the strace session had exported the variable, and the test runner inherited it. Re-run with the variable unset, the mutant failed. CI starts with a clean environment.

**tokenizers 1.0 changed its API.** `uv add tokenizers` picked 1.0.0 (released a week earlier), whose truncation and padding calls differ from 0.x. Fix: `tokenizers>=0.23.3,<1` until an upgrade is checked.

## 2026-12-22 · M2 slice 5

**A gateway test failed about one run in four, since slice 3.** `test_gateway_opens_the_breaker_and_skips_the_provider` moved the fake clock exactly 30 s past the moment the breaker opened. That moment came after retry waits with real random jitter, so the clock held an uneven float, and `(opened + 30) - opened` came out just under 30 in about a quarter of runs (a simulation of 100,000 runs: 25,158). The breaker stayed open and the test failed. Fix: the test moves 31 s; the exact 30 s boundary stays tested on the breaker alone, with round numbers. Consequence: slice 3 reported 21 mutations caught, but one of them (a tier with an empty list of models accepted by the settings) had been caught only by this flake. All 21 were re-run with the fixed test; that one survived, and a new test now catches it.

## 2026-12-21 · M2 slice 3

**The worker kill test broke when settings gained the model tiers.** The test starts a real worker and passes it every setting as an environment variable made with `str(value)`. The new dict settings came out as Python reprs (`{'ollama': ...}`), which pydantic-settings reads as JSON and rejects, so the worker never started and the test waited in vain. Fix: the test writes list and dict settings as JSON. Anything else that sets `LOTSE_LLM_PROVIDERS` or `LOTSE_LLM_TIERS` (the chart, in slice 10) must write JSON too.

**A mutant hung the unit tests.** The cancellation test waited on an event set by a call the gateway makes; a mutation that kept the breaker open skipped the call, and the wait never ended. Fix: the wait has a 5 s bound, so the mutant fails the test instead.

## 2026-12-20 · M1 slice 10

**`prevent_destroy` breaks a plain `terraform destroy`.** The project allows destroying `envs/demo` after a session, and the files bucket must survive it. Terraform refuses the whole plan when it would destroy a protected resource, and `terraform test` ignores the flag, so the tests could not show it. Fix: the runbook destroys every other module and resource by target.

**The worker container could not claim jobs locally.** The local `lotse` database had never been migrated in this container (the tests use `lotse_test`), so `claim_job` did not exist. Fix: `make migrate`. No code change.

**Assertions on IAM documents failed on types.** `resources` and condition `values` are sets, and a set never equals a list literal. Fix: compare with `toset(...)`.

## 2026-12-18 · M1 slice 9

**The iterative-scan test passed with the setting removed.** The local image `pgvector/pgvector:pg16` had moved from pgvector 0.8.7 to 1.0.0 when the container was rebuilt, and 1.0 scans iteratively by default. Found because a mutation removing `SET LOCAL hnsw.iterative_scan` survived; `EXPLAIN ANALYZE` showed the same HNSW plan returning 3 rows by default and 0 with the setting `off`. Fix: the test starts its transaction with the setting `off` (0.8's default), so it shows that `search` turns the scan on itself. The floating image tag is noted in `docs/pending.md`.

**A ranking test did not need the vector side.** Dropping the vector term from the rank fusion left every test green, because each test's question also matched by words. Fix: a test where no word matches and the vector alone must rank.

## 2026-12-15 · M1 slice 8

**A late job could make an old version current.** `finish_ingest` checked only that the document was still `processing`. If version 2 were registered while version 1 was being ingested, version 1's job would set the document `ready` at version 1, and version 2's job would then skip it for good. Found because a mutation removing a redundant `current_version` check survived. Fix: finishing leaves the document alone when a newer version exists, and a test registers version 2 mid-ingest.

**Ruff's ASYNC109 refused a `timeout` parameter again,** this time on `parse_and_chunk`. Fix: the pipeline wraps the call in `asyncio.timeout`; the runner kills its child on any cancellation, so the timeout still frees the worker.

## 2026-12-14 · M1 slice 5

**Two mutations survived and looked like passes.** Passing `-q` on top of the project's `addopts = "-q"` hides pytest's summary line, so a run with every test passing printed nothing. Behind that: five concurrent `complete` calls queued one job even without the row lock, because the requests happened not to overlap; and the "changed file" test used a file of another size, so the size check caught it before the checksum mattered. Fix: the race test now holds the first transaction open while the second runs, and the changed file has the same size. Mutation runs now print the summary line.

**Ruff's S608 flagged the access-checked queries.** They were built from a shared condition string, a false positive. Fix: the condition became the SQL function `collection_access`, so every query is a literal, and retrieval can reuse the same rule.

## 2026-12-10 · M1 slice 4

**Two worker tests passed with the code they guard removed.** The stop test ran with a concurrency of 1, so the loop sat waiting for a free slot and never reached the drain; the lost-lease test let the handler's own 5-second timeout cancel the attempt. Found by mutating the worker. Fix: the stop test leaves a slot free, and the lost-lease test uses a 60-second timeout and expects the cancel within 2 seconds.

## 2026-12-04 · M1 slice 2

**A check on two columns gets a generic name.** `CHECK (starts_with(s3_key, 'tenants/' || tenant_id::text || '/'))` was named `document_versions_check`, not after the key column, so a test matching the name failed. Fix: name the constraint (`s3_key_in_tenant_prefix`).

## 2026-11-25 · M1 slice 1

**No MinIO image to pull.** `minio/minio` tags are gone from Docker Hub, and `quay.io` is not reachable from the build sandbox. SeaweedFS and S3Mock tags could not be pulled either. Fix: RustFS, pinned by digest, after it passed the presigned upload, checksum, range and expiry checks the platform needs.

**An import-linter ignore must match a real import.** `lotse.core.storage -> botocore.*` failed with "No matches for ignored import"; the module imports `botocore.config` and `botocore.exceptions`, which the linter reports as `botocore`. Fix: ignore `lotse.core.storage -> botocore`.

## 2026-11-19 · M0

**The access line could not name the route template.** In the pinned FastAPI, an included router keeps its own routes, so `scope["route"].path` is `/me`, not `/v1/me`; the prefix lives on a private class. Fix: log the request path (ids, never content), truncated to 200 characters.

**The trace id was lost when a log line was formatted late.** The formatter read the current span, which is gone if a handler formats after the request (pytest's capture does; a queue handler would too). Fix: the access line stamps `request_id` and `trace_id` on the record when it is logged.

**uvicorn adds a coloured copy of each message.** Its records carry `color_message` with terminal escape codes. Fix: the formatter drops that field.

## 2026-11-16 · M0

**`ruff format` rewrote the design spec.** The pinned ruff formats Python code blocks inside Markdown, so `ruff format .` reflowed about 500 lines of `docs/system-design.md`. Fix: `extend-exclude = ["docs"]` in `pyproject.toml`; the spec holds reference sketches, not code to format.

**FastAPI's `root_path` parameter is deprecated.** The first approach to serving under `/api` used `FastAPI(root_path="/api")`; the pinned FastAPI warns that it is deprecated in favour of the server's `--root-path`, which requires the proxy to strip the prefix. Fix: an explicit setting, `LOTSE_API_PREFIX`. Routers and docs are mounted under it; `/healthz` and `/readyz` stay unprefixed for the kubelet and are also available under the prefix. No proxy rewriting is needed.

**Starlette's `TestClient` warns with httpx.** Fix: every test uses `httpx.AsyncClient` over `httpx.ASGITransport`.

**`minio/minio:latest` is not on Docker Hub.** MinIO stopped publishing images there. Nothing in M0 uses the object store, so it is not in `compose.yaml`. Decide in M1: a pinned older MinIO tag, or another S3-compatible server.

**The spec's deploy role could never be assumed.** Its trust policy matched `repo:<owner>/<repo>:ref:refs/heads/main`, but the deploy job names a GitHub environment, and then the token's subject is `repo:<owner>/<repo>:environment:demo`. Found by review, not by a failed deploy. Fix: trust the environment subject (ADR 0004).

**`terraform validate` passed code that would fail at plan time.** A `one()` over two ECR repositories only fails when values are known. Found by review. Fix: `deploy/terraform/envs/demo/tests/plan.tftest.hcl` runs the configuration against a mocked provider, in CI, without an AWS account.

**A budget with a tag filter can silently track nothing.** A cost filter on a tag only counts tags activated for cost allocation in the billing console. Fix: the budget covers the whole account.
