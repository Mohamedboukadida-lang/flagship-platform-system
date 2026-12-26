# 0015: The demo's models run in Ollama on a 16 GiB node

Status: accepted, 2026-12-26 (after M2). Decided by the owner. Built the same day in the chart (`templates/ollama.yaml`) and the Terraform defaults; not applied to AWS yet.

## Decision

The demo node grows from a `t3.medium` (2 vCPUs, 4 GiB, burstable) to an `m7i.xlarge` (4 vCPUs, 16 GiB, not burstable). Ollama runs in the cluster, from the chart, and serves every model the demo uses:

| Use | Model | Tier |
| --- | --- | --- |
| Embeddings (ADR 0005) | `nomic-embed-text` | none (embeddings client) |
| Query rewrite | `qwen2.5:3b` | `cheap` |
| Answers | `qwen2.5:7b` | `strong` (and `local`) |

The `judge` tier (`llama3.1:8b`) is not pulled on the demo: it only runs evaluations, which run elsewhere (ADR 0012). ADR 0004 (one instance, k3s) and ADR 0009 (Ollama for every tier) stand; this records where Ollama lives.

## Why

- **Privacy holds.** No tenant text leaves the deployment, no model key exists, and no third party is in the data path. That is the promise ADR 0009 was made for. `OLLAMA_NO_CLOUD=1` also stops the server's own calls to ollama.com (cloud models, recommendations).
- **Embeddings stay as they are.** Chunks are `vector(768)` from `nomic-embed-text`. A hosted embedding model of another size would mean a migration and re-embedding every chunk.
- **The behaviour is measured.** The slice 9 baseline ran these exact models on 4 CPUs: a turn took 12.8 s at the median and 19.3 s at p95 (`evals/baselines/rag.md`). The demo shows that number, not a guess.
- **Not burstable.** Inference holds the CPUs for seconds at a time. A `t3` runs out of CPU credits under that and slows to its baseline, or bills extra in unlimited mode.
- **It fits.** Ollama 0.40.25 with the three models loaded at an 8k context took 8.3 GiB, and 8.6 GiB during a 3,600-token prompt (measured on the build machine: 7B 5.2 GiB, 3B 2.5 GiB, embeddings 0.4 GiB). With the stack at about 3 GiB (runbook budget), about 4 GiB stays free for rollouts and the worker's peaks.

## Costs of this choice

- **About 5 times the hourly cost.** On demand in `eu-central-1`, about 0.24 USD an hour against about 0.05 for the `t3.medium` (third-party price trackers, 2026-12-26; check the AWS price list before applying). Running all month that is about 176 USD. The demo must stay stopped outside demo hours: the 30 USD budget alarm leaves room for roughly 90 running hours a month after the disk and the public address.
- **Slow answers.** 13 to 20 seconds a turn, far from the spec's target of 8 s at p95, which assumes a hosted model. ADR 0014 shows no text before the whole answer exists, so the console (M3) must show progress during that wait.
- **A bigger disk.** The models take about 7 GB: the root volume grows from 30 to 50 GB. They are pulled once and kept on a volume, so a stop and start does not pull them again.
- **One more workload on the one node.** An Ollama crash or OOM takes chat and uploads down until it restarts. The gateway's breaker then fails calls fast, and ingest jobs retry.

## Alternatives

- **Hosted EU chat, Ollama for embeddings only, on an 8 GiB node.** Fast answers near the spec's target and a smaller node, but an account, a key, a cost per token, and tenant text leaving the deployment, which would revise ADR 0009.
- **A separate GPU node, started for demos.** Fast and private, but the highest hourly cost, the most Terraform, and new accounts often have a GPU quota of zero to raise first.
- **Graviton (`m7g.xlarge`).** About a fifth cheaper an hour, but the image is built for x86 only and the reranker ships the AVX2 model file. It would need a multi-arch image and the arm64 model file (`docs/pending.md`).
- **Keep the demo without models.** Free, but the demo could not show an upload or an answer.
