# 0012: An evaluation harness of our own, with evidence strings as ground truth

Status: accepted, 2026-12-24 (M2 slice 9).

## Decision

The RAG golden set runs through `lotse.evals`, a small package of our own, not DeepEval or Ragas.

| Part | Choice |
| --- | --- |
| Where | `backend/src/lotse/evals/`: `metrics.py` (pure functions), `dataset.py`, `judge.py`, `runner.py`, `report.py`, `rag.py` (the command). Import-linter forbids the application (`core`, `llm`, `modules`, `main`, `worker`) from importing it |
| Data | `evals/datasets/rag/corpus/<tenant>/*.md` and `evals/datasets/rag/<tenant>.jsonl`, 80 cases per demo tenant. All synthetic |
| Ground truth | Evidence: short strings that one of the six sources shown to the answer step must contain (case and whitespace ignored). Not chunk ids. The loader refuses a case whose evidence or canary is not in its tenant's corpus |
| Path | The real one. A database of its own (`lotse_eval`, dropped and created each run), documents registered, uploaded to the object store and completed through `documents.service`, the ingestion job run in process, then for each case the chat turn's steps: `rag.rewrite`, `rag.retrieve`, `rag.rerank`, `rag.answer` |
| Faithfulness | The `judge` tier (Llama 3.1 8B, another family than the answer model, ADR 0009) at temperature 0, prompt `eval/faithfulness/v1`. One verdict per sentence, against the sources that sentence cites, each verdict after a quote of the backing words. A sentence the judge skips counts as unsupported. Judging is a step of its own, cached apart from the answers |
| Judge check | `evals/datasets/judge/faithfulness.jsonl`: 45 sentences labelled by hand (30 from baseline answers, 15 supported sentences with one fact changed), split dev and test. `python -m lotse.evals.judge_check` reports accuracy, the share of supported sentences kept and of unsupported ones caught |
| Statistics | Means with a 95 percent percentile bootstrap interval (2,000 resamples, fixed seed, numpy). Latency as p50 and p95 |
| Cache | One JSON file per result in `evals/.cache/rag/` (ignored by git), keyed by the sha256 of the inputs a result depends on: dataset, case, mode, settings, models, prompt hashes, reranker file, chunking. A rewrite is keyed by its own inputs only (dataset, history turns, budget, tiers, rewrite prompt), so a change of the answer prompt reuses the rewrites and compares like with like; a record's key also names the rewrite it was made from. Judgements are keyed by their answer, the judge prompt and the judge tier. Before the timed rewrites, one untimed rewrite loads the model. A stopped run resumes; a changed prompt reruns only what it touches. Code is not in the key: after changing the pipeline's or the harness's code (an output schema, the answer step), delete the cache or pass a new `--cache` |
| Output | `evals/baselines/rag.json` (every per-case score, for the M4 gate's paired comparison) and `evals/baselines/rag.md` (the ablation table) |

## Why

- **Evidence strings survive re-chunking.** Chunk size is one of the settings the golden set tunes (spec section 10). Chunk ids or ordinals would change with it and make every case stale. A string that must appear in a retrieved source does not.
- **The real path, not a re-implementation.** The harness calls the same service functions as the chat turn. A retrieval change or a prompt change is measured as users would get it, and a broken ingestion fails the run rather than scoring a smaller corpus.
- **No new framework for four formulas.** Recall, MRR, abstention accuracy and injection resistance are a few lines each; faithfulness is one judge call. DeepEval and Ragas bring their own model clients, which would bypass the gateway, its ledger and the rule that only `llm/` talks to models (import-linter). They also bring a large dependency tree for a public repository that is audited with `make audit`.
- **Rewrites run first, once per case.** The rewrite does not depend on the retrieval mode. On one machine Ollama cannot hold the rewrite, answer, judge and embedding models at once; interleaving them would reload a model inside the rewrite's 3-second budget and measure the machine instead of the pipeline.

## The judge, measured

The first prompt asked for a bare verdict. It caught every unsupported sentence but rejected about a third of the supported ones, several of them word-for-word restatements, so the first baseline's 0.90 faithfulness mostly measured the judge. The prompt now asks for the backing quote first and says that rewording, shortening and applying a general rule are supported. It was changed on the dev half of the labels only.

| Prompt | Split | Accuracy | Supported kept | Unsupported caught |
| --- | --- | --- | --- | --- |
| Bare verdict | dev (23) | 0.74 | 0.60 | 1.00 |
| Bare verdict | test (22) | 0.86 | 0.77 | 1.00 |
| Quote first (v1) | dev (23) | 0.91 | 0.87 | 1.00 |
| Quote first (v1) | test (22) | 0.86 | 0.92 | 0.78 |

On the test half the two prompts are equally accurate; the new one errs both ways instead of one. Faithfulness from this judge is a regression signal with an error of several points, not a measurement to two decimals.

## Costs

- Our metrics are not comparable with numbers published for DeepEval or Ragas: their faithfulness splits answers into claims, ours judges whole sentences.
- An evidence string can be found in a source that does not answer the question (a common phrase). The strings are chosen to be specific, and the loader only checks that they exist.
- A judge from one small model family is noisy (see above). The M4 gate compares per-case scores with the stored baseline rather than trusting an absolute number, and a judge prompt changes only with `judge_check` run on both halves.
- 45 labels are few: one item is two points of agreement. More labels come from the forensics viewer's "make a golden case" button (M4).
- The harness creates superuser connections to drop and create its database and its tenants, as the seed and the tests do. It never runs in a request path.

## Alternatives

- **DeepEval** (named in the spec): see above. Its pytest integration is the part we would miss; `backend/tests/evals/` can add markers in M4.
- **Chunk ids as ground truth:** stable only for one chunking; rejected.
- **An LLM-written golden set:** faster to make, but a model writing the questions and a model of the same kind answering them would share blind spots. Written by hand instead, with the evidence checked by the loader.
