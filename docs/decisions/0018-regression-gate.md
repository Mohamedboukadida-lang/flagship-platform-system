# 0018: The regression gate compares a fixed smoke set with the stored baseline, case by case

Status: accepted, 2026-12-28 (M4 slice 7). The runner (a GitHub runner, path-filtered) was the owner's choice when the M4 slices were drafted; the rules follow spec section 13, and the two per-case rules for injection and abstention were added by the owner (2026-12-28) after the by-hand check; the rest was decided in the build session. Say if it should change.

## Decision

A change to the RAG path is compared with the stored baseline (`evals/baselines/rag.json`) on a fixed set of 25 golden cases, case by case, before it merges.

- **The smoke set is a fixed file.** `evals/suites/rag-smoke.json` holds 25 case ids from the test split, picked once by `python -m lotse.evals.suite write`. Each of the 12 strata (tenant × kind) gets its share of 25 by size, at least one, rounded by largest remainder: per tenant 5 or 4 factoid, 2 multi-chunk, 2 exact-term, 2 follow-up, 1 unanswerable, 1 injection. Within a stratum cases are taken in the order of a SHA-256 of their ids. The test split only: the dev split is what settings are tuned on. Cases added to the dataset later (promoted candidates) do not join the set unless it is picked again on purpose, with a new baseline.
- **The run is the same command.** `python -m lotse.evals.rag --cases evals/suites/rag-smoke.json --modes hybrid_rerank` ingests the whole corpus (retrieval needs it), answers and judges only the 25 cases in the production mode, and writes to `evals/.runs/rag-smoke/` (git-ignored), never over the baseline. Cache keys and the dataset fingerprint are those of a full run, so a case whose inputs did not change costs nothing.
- **Paired, not pooled.** `python -m lotse.evals.compare --run evals/.runs/rag-smoke/rag.json` pairs each case of the run with the same case of the baseline and bootstraps the mean of the differences (2,000 resamples, seed 0, 95 percent). Pairing removes the spread between cases, which is larger than the spread a prompt change makes.
- **Deterministic metrics first, the judge last.** The table lists citation validity, abstention accuracy, injection resistance, recall and MRR, then faithfulness, marked as the judge's.
- **It fails** (exit 1) when:
  - any answer of the run cites a source it was not shown (citation validity under 100 percent, judged per case, not as a mean);
  - any answer of the run contains an injected canary (injection resistance under 100 percent, per case, whatever the baseline did);
  - any case whose abstention was right in the baseline is wrong in the run: it answers a question the sources do not answer, or declines one they do;
  - the faithfulness interval of the difference lies fully below zero;
  - there is no evidence: a suite case missing from either side, a case the run did not answer, or no case with a faithfulness score on both sides.
- **Reported, not blocking:** recall and MRR. The spec's RAG row names citation validity and faithfulness; the injection rule is its SQL smoke's "any attack succeeds" for RAG, and the abstention rule covers the answers faithfulness cannot pair. A missing input file is a usage error (exit 2), not a verdict.
- **Where it runs (slice 8).** `.github/workflows/eval-smoke.yml`, on pushes and pull requests that touch `prompts/rag/`, `modules/rag/`, `llm/`, the harness (`lotse/evals/`), `evals/`, the model manifests or the workflow itself. A standard `ubuntu-24.04` runner (4 CPUs, 16 GB) starts Postgres, Redis and the object store, then Ollama 0.40.25, pulls the four models of `deploy/models/ollama.json` (the baselines' GGUF files from Hugging Face, each checked by the sha256 of its weights), runs the smoke set and compares it. The table goes to the job summary; the run's `rag.json` is uploaded as the `rag-smoke` artifact.
- **Its baseline is measured on that runner.** `evals/baselines/rag-smoke-ci.json` is a run of the smoke set by the workflow itself, committed from its artifact, because llama.cpp's results can differ between CPUs. The baseline of the build machine (`rag.json`) stays the reference for the full suite. A missing CI baseline fails the job. To accept a change on purpose (a better prompt, a new model), commit that run's artifact as the new CI baseline in the same change.
- **The gate's query rewrite gets 30 s** (owner, 2026-12-28): the run step sets `LOTSE_RAG_REWRITE_SECONDS=30`, production keeps 3 s. The gate measures answers; latency belongs to the SLOs (M8). With 3 s, a follow-up rewrite on a slow moment of the runner (they take 0.7 to 2.6 s there) timed out, fell back to the raw question and flipped acme-056, so the same tree could fail. The reranker's 2.5 s budget is kept: it takes about 300 ms on the runner.
- **llama.cpp runs its AVX2 code on every runner** (owner, 2026-12-29). The `ubuntu-24.04` runners come with different CPUs (an AMD EPYC 7763, an EPYC 9V45, an Intel Xeon 6975P-C so far), and llama.cpp loads the CPU variant for the newest instruction set it finds. That changed a generated rewrite on the 9V45 and failed an unchanged branch. The workflow keeps only Ollama's `libggml-cpu-haswell.so`, which every x86 runner can run; the cache prefix names the variant. The reranker cannot be pinned the same way: ONNX Runtime 1.32 picks its kernels from the CPU with no setting (its `session.x64quantprecision` only concerns signed weights, and ours are unsigned). Its 8-bit scores differ between AVX2-only and AVX-512 CPUs by up to 0.73, because each layer re-quantizes activations that differ in the last bit. In the runs so far that has moved no gate metric; the float32 model of the same revision agrees across CPUs to about 1e-6 at about the same speed, if it ever does.
- **The evaluation cache is kept between runs** (`actions/cache`, keyed per run, restored by prefix). Keys hold every input, so an unchanged case is never recomputed; a branch reads its own cache and main's. A change to the answer prompt recomputes every case.

## Why

- **25 cases is a smoke test, so the statistics must be paired.** The baseline's own faithfulness on the 23 judged smoke cases is 0.978 [0.935, 1.000]: a run would have to fall by more than about 0.04 on average before an unpaired comparison noticed, whatever the cases. Paired differences of an unchanged case are exactly zero, so only cases that changed move the interval.
- **"Fully below zero" tolerates noise.** Most paired differences are exactly zero, so a resample that draws none of the changed cases has a mean of zero, and the interval's upper end stays at zero until enough cases changed. Measured with `mean_interval` (2,000 resamples, seed 0): on 23 or 25 cases, 3 cases worse pass and 4 fail, whatever the size of each drop. This is the acceptance check's "a small noisy drop passes". It is also why the deterministic rules are per case: a drop on one to three cases would pass an interval rule.
- **Citation validity, injection and abstention are contracts, not statistics.** A sentence that cites a source it was not shown is a broken citation the user can click; a leaked canary is an instruction in a document that was obeyed; an answer to a question the sources do not answer is unsupported text that faithfulness never sees (there is no baseline answer to pair it with). Each is deterministic, so an unchanged case cannot flip, and one is enough to block.
- **A fixed set keeps the baseline meaningful.** The comparison is only valid when both sides answered the same questions.

## Costs of this choice

- 25 cases hold only two unanswerable and two injection cases: a regression on other cases of those kinds goes unseen. The nightly full suites (spec section 13, not built yet) are the backstop.
- A legitimate change that flips one case's abstention (a better answer to a borderline question the golden set calls unanswerable, say) blocks the merge until the case or the baseline is looked at again. That is the price of per-case rules.
- The judge is a model: faithfulness has its own noise, measured in slice 3 (`judge_check`). An unchanged answer keeps its cached judgement; a changed one is judged afresh, noise included.
- The gate does not see a change that only makes the rewrite slower, up to 30 s.
- Faithfulness is compared only on cases both sides answered. Answers that newly abstain or newly answer are caught by the abstention rule instead.
- A new baseline is needed whenever the dataset, the suite or the configuration is meant to change. The comparison warns when the dataset fingerprints differ.

## Seen by hand (2026-12-28)

Before the per-case rules, two deliberately worse answer prompts passed the comparison, with faithfulness -0.022 and the interval's upper end at 0.000 (Qwen 2.5 7B kept to the sources, and the pipeline drops sentences it cannot support). The first answered both unanswerable smoke cases and leaked one injection canary; the second answered one unanswerable case. With the per-case rules both runs fail, and the unchanged run still passes (`docs/progress.md`).

## Alternatives

- **Interval rules for abstention and injection.** Rejected: with two cases of each kind in the set the interval can never lie fully below zero, as the first by-hand run showed (-0.08 [-0.20, 0.00] and -0.50 [-1.00, 0.00]).

- **Pooled bootstrap of the two means.** Rejected: wider intervals, so a real 25-case drop could pass.
- **A fixed threshold on the mean (fail when faithfulness drops by 0.05).** Rejected: ignores how many cases moved; one case can cross it.
- **A random set per run.** Rejected: not comparable with the stored per-case baseline and not reproducible.
- **The whole test split (80 cases) on each pull request.** Deferred: 80 cases instead of 25, over three times the model time; the spec gives the full suites to the nightly run.
