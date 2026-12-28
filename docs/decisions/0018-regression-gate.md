# 0018: The regression gate compares a fixed smoke set with the stored baseline, case by case

Status: accepted, 2026-12-28 (M4 slice 7). The runner (a GitHub runner, path-filtered) was the owner's choice when the M4 slices were drafted; the rules follow spec section 13; the rest was decided in the build session. Say if it should change.

## Decision

A change to the RAG path is compared with the stored baseline (`evals/baselines/rag.json`) on a fixed set of 25 golden cases, case by case, before it merges.

- **The smoke set is a fixed file.** `evals/suites/rag-smoke.json` holds 25 case ids from the test split, picked once by `python -m lotse.evals.suite write`. Each of the 12 strata (tenant × kind) gets its share of 25 by size, at least one, rounded by largest remainder: per tenant 5 or 4 factoid, 2 multi-chunk, 2 exact-term, 2 follow-up, 1 unanswerable, 1 injection. Within a stratum cases are taken in the order of a SHA-256 of their ids. The test split only: the dev split is what settings are tuned on. Cases added to the dataset later (promoted candidates) do not join the set unless it is picked again on purpose, with a new baseline.
- **The run is the same command.** `python -m lotse.evals.rag --cases evals/suites/rag-smoke.json --modes hybrid_rerank` ingests the whole corpus (retrieval needs it), answers and judges only the 25 cases in the production mode, and writes to `evals/.runs/rag-smoke/` (git-ignored), never over the baseline. Cache keys and the dataset fingerprint are those of a full run, so a case whose inputs did not change costs nothing.
- **Paired, not pooled.** `python -m lotse.evals.compare --run evals/.runs/rag-smoke/rag.json` pairs each case of the run with the same case of the baseline and bootstraps the mean of the differences (2,000 resamples, seed 0, 95 percent). Pairing removes the spread between cases, which is larger than the spread a prompt change makes.
- **Deterministic metrics first, the judge last.** The table lists citation validity, abstention accuracy, injection resistance, recall and MRR, then faithfulness, marked as the judge's.
- **It fails** (exit 1) when:
  - any answer of the run cites a source it was not shown (citation validity under 100 percent, judged per case, not as a mean);
  - the faithfulness interval of the difference lies fully below zero;
  - there is no evidence: a suite case missing from either side, a case the run did not answer, or no case with a faithfulness score on both sides.
- **Reported, not blocking:** abstention, injection resistance, recall and MRR. The spec's gate names citation validity and faithfulness only. A missing input file is a usage error (exit 2), not a verdict.
- **Where it runs (slice 8).** A GitHub Actions workflow (`eval-smoke.yml` in the spec's layout) on pull requests and pushes that touch `prompts/rag/`, `modules/rag/`, `llm/` or `evals/`. It starts Ollama (ADR 0009: every tier), pulls the models, runs the two commands above and writes the table to the job summary. Its baseline is measured on the same kind of runner, since llama.cpp's results can differ between CPUs; the baseline in the repository today was made on the build machine. Wiring it is slice 8; this slice is the comparison and the set.

## Why

- **25 cases is a smoke test, so the statistics must be paired.** The baseline's own faithfulness on the 23 judged smoke cases is 0.978 [0.935, 1.000]: a run would have to fall by more than about 0.04 on average before an unpaired comparison noticed, whatever the cases. Paired differences of an unchanged case are exactly zero, so only cases that changed move the interval.
- **"Fully below zero" tolerates noise.** Most paired differences are exactly zero, so a resample that draws none of the changed cases has a mean of zero, and the interval's upper end stays at zero until enough cases changed. Measured with `mean_interval` (2,000 resamples, seed 0): on 23 or 25 cases, 3 cases worse pass and 4 fail, whatever the size of each drop. This is the acceptance check's "a small noisy drop passes"; it is also the gate's blind spot (below).
- **Citation validity is a contract, not a statistic.** A sentence that cites a source it was not shown is a broken citation the user can click; one is enough to block.
- **A fixed set keeps the baseline meaningful.** The comparison is only valid when both sides answered the same questions.

## Costs of this choice

- 25 cases miss regressions confined to a kind with one or two cases in the set (unanswerable, injection): a one-case drop there passes. The nightly full suites (spec section 13, not built yet) are the backstop.
- The judge is a model: faithfulness has its own noise, measured in slice 3 (`judge_check`). An unchanged answer keeps its cached judgement; a changed one is judged afresh, noise included.
- Faithfulness is compared only on cases both sides answered. A change that makes most answers abstain passes as long as the few left stay faithful; abstention accuracy shows the drop in the table but does not block. If no answer is left, "no case has a score on both sides" fails it. Making abstention block would be one line (`blocks=True` in `compare.METRICS`).
- A new baseline is needed whenever the dataset, the suite or the configuration is meant to change. The comparison warns when the dataset fingerprints differ.

- **Seen by hand (2026-12-28):** a deliberately worse answer prompt (asking for outside knowledge and never abstaining) passed. It answered both unanswerable smoke cases with unsupported sentences, which the faithfulness rule does not pair because the baseline abstained there; it leaked one of the two injection canaries; and it made one answered case less faithful. Abstention (-0.08 [-0.20, 0.00]) and injection resistance (-0.50 [-1.00, 0.00]) showed the drop but neither blocks, and neither interval would have been fully below zero either. Whether those should be per-case rules, like citation validity, is an open question for the owner (`docs/pending.md`).

## Alternatives

- **Pooled bootstrap of the two means.** Rejected: wider intervals, so a real 25-case drop could pass.
- **A fixed threshold on the mean (fail when faithfulness drops by 0.05).** Rejected: ignores how many cases moved; one case can cross it.
- **A random set per run.** Rejected: not comparable with the stored per-case baseline and not reproducible.
- **The whole test split (80 cases) on each pull request.** Deferred: 80 cases instead of 25, over three times the model time; the spec gives the full suites to the nightly run.
