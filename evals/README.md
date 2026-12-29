# Evaluation

The golden set for document Q&A (spec section 10, ADR 0012). Everything here is synthetic.

| Path | What |
| --- | --- |
| `datasets/rag/corpus/<tenant>/` | The documents, Markdown. Two demo tenants: `acme` (staff policies) and `globex` (heat pump documentation). Each has two sections with an injected instruction and a canary word |
| `datasets/rag/<tenant>.jsonl` | 80 cases per tenant: 30 factoid, 12 multi-chunk, 12 exact-term, 12 follow-up (with history), 10 unanswerable, 4 injection. `split` is dev or test; `subset` marks the 20 per tenant that every mode answers |
| `datasets/judge/faithfulness.jsonl` | 45 sentences labelled by hand for the faithfulness judge: from baseline answers, and supported sentences with one fact changed |
| `baselines/rag.md`, `rag.json` | The last baseline: the ablation table, and every per-case score |
| `baselines/rag-notes.md` | What the baseline's numbers mean, by hand. Update it with each new baseline |
| `suites/rag-smoke.json` | The 25 test cases the regression gate runs, stratified by tenant and kind (ADR 0018). Fixed: picked once with `python -m lotse.evals.suite write` |
| `baselines/rag-ci.json` | The full suite's baseline, measured and committed by the `eval-nightly` workflow (ADR 0019) |
| `baselines/rag-smoke-ci.json` | The smoke set's baseline measured by the `eval-smoke` workflow on its runner, which the gate in CI compares with |
| `.runs/` | Runs of a suite, compared with the baseline (ignored by git) |
| `.cache/` | Results of earlier runs, reused when their inputs (data, settings, models, prompts) did not change (ignored by git). Code is not in the key: delete it after changing the pipeline's or the harness's code |

## Running it

Needs the local stack (`make up`), the reranker (`make models`) and Ollama with these models:

```bash
ollama pull qwen2.5:3b
```

```bash
ollama pull qwen2.5:7b
```

```bash
ollama pull llama3.1:8b
```

```bash
ollama pull nomic-embed-text
```

Ollama's default context of 4,096 tokens is too short for six sources and a 2,048-token answer. Start it with `OLLAMA_CONTEXT_LENGTH=8192`.

Then, from the repository root:

```bash
LOTSE_RERANK_MODEL_DIR=models/rerank uv run python -m lotse.evals.rag
```

It drops and creates the database `lotse_eval` (never `lotse`), ingests the corpus, runs the rewrites, then every case in four retrieval modes (`keyword`, `vector`, `hybrid` and `hybrid_rerank`), then the judgements. All modes get retrieval metrics on every case. `hybrid_rerank`, the production path, also answers and judges every case; the other modes answer the subset. It writes `evals/baselines/rag.json` and `rag.md`.

Options: `--modes`, `--generate-all MODE ...`, `--no-generate` (retrieval only, a few minutes), `--limit N` (the first N cases per tenant, for a quick try with `--out` elsewhere), `--cases SUITE` (only the cases of a suite file; output to `evals/.runs/SUITE/` unless `--out` says otherwise). Settings come from `.env` as for the API, so `LOTSE_RAG_*` variables change what is measured.

## Comparing with the baseline

The regression gate (ADR 0018) runs the smoke set in the production mode and compares it with `baselines/rag.json`, case by case:

```bash
LOTSE_RERANK_MODEL_DIR=models/rerank uv run python -m lotse.evals.rag --cases evals/suites/rag-smoke.json --modes hybrid_rerank
```

```bash
uv run python -m lotse.evals.compare --run evals/.runs/rag-smoke/rag.json
```

The first writes to `evals/.runs/rag-smoke/`, never over the baseline. Unchanged cases come from the cache; on 4 CPUs an unchanged run took 26 s (the ingestion), and a changed answer prompt (every case answered and judged afresh) 14 to 16 minutes. The second prints the table and exits 1 when an answer cites a source it was not shown or contains an injected canary, when a case's abstention was right in the baseline and is wrong now, when the faithfulness interval of the difference lies fully below zero, or when a case has no score to compare; 2 when an input file is missing.

In CI, `.github/workflows/eval-smoke.yml` runs both commands on the paths that change answers, against `baselines/rag-smoke-ci.json` instead: a baseline measured on the same kind of runner, since the same inputs can give a different case on another CPU. It gives the query rewrite 30 s (`LOTSE_RAG_REWRITE_SECONDS`) instead of production's 3 s, so a slow moment of the runner does not change a case, and runs llama.cpp's AVX2 code on every CPU (ADR 0018), without llama-server's prompt cache (`LLAMA_ARG_CACHE_RAM=0`), which otherwise grows by up to 8 GiB per model over a long run. The models come from `deploy/models/ollama.json`, pinned by the sha256 of their weights (`python3 deploy/models/ollama_pull.py deploy/models/ollama.json` pulls them into a local Ollama the same way). The job's summary holds the table; the run's `rag.json` is the `rag-smoke` artifact and is also printed in the log. To accept a change that moves the scores on purpose, commit that file as `baselines/rag-smoke-ci.json` in the same change.

Every night, `.github/workflows/eval-nightly.yml` runs the full suite on the same setup and compares all 160 cases in `hybrid_rerank` with `baselines/rag-ci.json` (`python -m lotse.evals.compare --all-cases`). On `main`, a pass with changed scores commits the run as the new baseline, and a regression opens an issue titled "Nightly RAG evaluation regressed" (or comments on the open one) and leaves the baseline as it is (ADR 0019). It can also be started by hand from the Actions tab.

To try a prompt before committing it, copy `prompts/` elsewhere, add the new version there, and run with `LOTSE_PROMPTS_DIR` pointing at the copy and `--out` elsewhere.

## Checking the judge

Before changing `prompts/eval/faithfulness` or the judge tier's model:

```bash
uv run python -m lotse.evals.judge_check
```

It prints accuracy, the share of supported sentences kept and of unsupported ones caught, for the dev and test halves (ADR 0012 has the current figures). Tune on dev; report test.

## Adding a case

Add a line to the tenant's `.jsonl`. Evidence strings must appear word for word (case and spacing aside) in that tenant's corpus; the loader refuses the file otherwise. Keep each string specific enough that it does not occur in an unrelated section.

A failed chat turn of a demo tenant can be promoted to a candidate from its trace (`POST /v1/traces/{trace_id}/promote`). To turn the candidates into lines:

```bash
uv run python -m lotse.evals.candidates export --tenant acme >> /tmp/acme-candidates.jsonl
```

Each line is a draft: its evidence is the whole text of each cited passage, its split `dev`, and a turn that failed before answering becomes `unanswerable`. Shorten the evidence to the fact that answers the question, check the kind and the split, then append the line to `acme.jsonl`. Candidates already in the file are skipped; notes on each go to stderr. Only tenants with a corpus here can be exported: a real tenant's candidates hold its content and stay in its database.
