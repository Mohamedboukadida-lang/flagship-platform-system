# 0019: The nightly evaluation runs the full suite and commits its baseline to `main`

Status: accepted, 2026-12-29 (M4 slice 9). That a passing night commits the baseline to `main` itself was the owner's choice (2026-12-29); the rest was decided in the build session. Say if it should change.

## Decision

- `.github/workflows/eval-nightly.yml` runs every night at 01:17 UTC and by hand (`workflow_dispatch`). It runs the full RAG suite (every mode; all 160 cases answered in `hybrid_rerank`, 40 in each of the others) on a standard `ubuntu-24.04` runner, set up exactly like the gate (`.github/actions/rag-eval-setup`: the models pinned by digest, llama.cpp's AVX2 code, the 30 s rewrite budget; ADR 0018).
- `python -m lotse.evals.compare --all-cases` compares every case in the production mode with `evals/baselines/rag-ci.json`, by the gate's rules. The other modes are stored in the baseline for comparing modes, and open no issue.
- On `main`:
  - a pass whose scores differ from the baseline's commits the run as the new baseline, as `github-actions[bot]`, with the run's link in the message. Unchanged scores commit nothing (the date in the file changes every night);
  - the first run, with no baseline, becomes it;
  - a regression opens an issue titled "Nightly RAG evaluation regressed" with the table, or comments on that issue while it is open, leaves the baseline as it is, and fails the run.
- On any other ref it only reports. Nothing else writes to the repository: the job's token has `contents: write` and `issues: write`, and the workflow `contents: read`.
- It shares the gate's evaluation cache. A night with no change answers nothing and takes minutes, and the nightly's cache on `main` is one that pull requests can read.

## Why

- The smoke set (25 cases) can miss a drop that touches few cases; all 160 give the faithfulness interval about two and a half times less width, and every per-case rule sees every case.
- A baseline measured by the same workflow on the same setup, since the build machine's results differ (ADR 0018).
- The owner's choice of a commit over a pull request: pull requests opened with the Actions token start no CI runs, and need a repository setting before the token may open them at all.

## Costs of this choice

- **The bar moves with every passing night.** A decline in steps each too small to fail would go unnoticed, since each night compares with the night before. The per-case rules do not drift (a case that turned wrong fails, and the baseline then keeps it right), but faithfulness and the reported recall can. The history of `rag-ci.json` on `main` shows every step.
- Commits by the Actions token start no workflows, so `ci` does not run on them. They change one data file.
- Once `main` is protected, the Actions bot must be allowed to bypass the rule, or the push fails (and the run with it).
- About 2.5 hours of a runner when the answers have to be recomputed (2 h 25 min measured on the branch). Free for a public repository.
- Issues opened by the bot have the scores only, never content.
- GitHub turns off schedules in a repository without activity for 60 days.

## Alternatives

- **A pull request with the new baseline:** reviewed, but its CI would not start on its own, and it needs the Actions setting.
- **Report only:** never writes to the repository; a person commits the baseline when the bar should move. Stays an option if the moving bar turns out to hide a decline.
- **The production mode only:** saves the other modes' 120 answers. The fallback if the full suite stops fitting into 6 hours.
- **Comparing every mode:** the other modes are for choosing a mode, not for production; an issue for them would be noise.
