# 0010: A multilingual cross-encoder on the CPU, in the API process

Status: accepted, 2026-12-22 (M2 slice 6). The model choice is the owner's.

## Decision

Retrieval hits are reranked by `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1`. It is a 12-layer multilingual MiniLM, distilled from XLM-R and trained on mMARCO, with an Apache-2.0 licence. The pipeline is:

| Part | Choice |
| --- | --- |
| Runtime | `onnxruntime` and `tokenizers` in the API process. No PyTorch, no `transformers`, no model server |
| Model file | The repository's own ONNX export `onnx/model_quint8_avx2.onnx` (118 MB, 8-bit, runs on any x86-64 CPU with AVX2), saved as `model.onnx`, plus `tokenizer.json` |
| Pinning | `deploy/models/rerank.json` holds the repository, a full commit hash (`1427fd65…`, never a branch) and a sha256 per file. `deploy/models/fetch.py` (standard library only) downloads, checks each hash and keeps files that already match. A wrong hash fails the build |
| Where it lives | Downloaded during the image build into `/app/models/rerank`, in its own layer. Locally, `make models` puts it in `models/rerank` (ignored by git) |
| Switch | `LOTSE_RERANK_MODEL_DIR`. Unset means no reranker: the fused order stands. Set, the API loads the model at startup and refuses to start if it is broken |
| Scores | Raw logits, higher is more relevant. The model was trained with a listwise loss, so a sigmoid of the logit would not be a calibrated probability. The abstention threshold (`LOTSE_RAG_ABSTAIN_THRESHOLD`) stays unset until the golden set calibrates it on these logits (slice 9) |
| Work per request | The top `LOTSE_RAG_RERANK_CANDIDATES` fused hits (10) are scored and the best `LOTSE_RAG_RERANK_KEEP` (6) kept. Pairs are truncated longest-first at 512 tokens and run 4 at a time, on one dedicated thread with 2 intra-op threads |
| Failure | After `LOTSE_RAG_RERANK_SECONDS` (2.5 s), or on any error, the fused order is kept and the fallback is logged with a reason and counts, never text. Runtime errors are re-raised without their message, which can quote the passage |
| Telemetry | `ORT_DISABLE_TELEMETRY=1` is set by `lotse.llm` before onnxruntime loads, and in the image |

## Measurements

Measured in the API image on a 4-core x86-64 machine with 2 inference threads, the demo node's vCPU count. A t3.medium may be slower.

| What | Result |
| --- | --- |
| Latency per 512-token pair | About 0.16 s. 10 candidates: about 1.6 s. 30 candidates: about 4.2 s |
| Token cap | 30 pairs: 1.8 s at 256 tokens, 3.0 s at 384, 4.2 s at 512. Chunks are up to about 400 tokens (`TARGET_TOKENS`), so 256 would cut most of them |
| Memory | Tokenizer about 280 MiB, ONNX session about 145 MiB, Python and libraries about 46 MiB. Over 10 varied requests of 12 pairs, resident memory levels out at 658 MiB. All 12 pairs in one run peaked at 940 MiB. With onnxruntime's memory pattern on, memory grew from 841 to 1,242 MiB on the second request |
| Ranking | German, English and English-to-German checks rank the relevant passage first. Example logits: 3.42 for the relevant passage, −3.51 for the unrelated one |

## Why

- **Multilingual.** Tenants hold mixed German and English documents, and an English question must find a German passage. English-only rerankers (`ms-marco-MiniLM-L-6-v2`) do not handle this.
- **Nothing leaves the machine.** That is the platform's privacy promise, and ADR 0009 keeps all models local for the same reason. Hosted rerank APIs (Cohere, Voyage) would send every question and passage out.
- **No PyTorch.** onnxruntime, numpy and tokenizers add about 140 MB to the virtualenv (74, 56 and 12 MB). Torch with `sentence-transformers` would add well over 700 MB to an image that already runs on a 4 GiB node.
- **Baked into the image.** The pod starts without network access to Hugging Face, the model cannot change under a running deployment, and the build fails loudly on a changed file.

## Costs of this choice

- **Spec deviation.** The spec budgets 250 ms for reranking 30 chunks. On two vCPUs that is out of reach: 30 chunks take about 4 s. The defaults rerank 10 candidates within 2.5 s. Slice 9's ablation (hybrid with and without rerank) measures what this buys. A smaller model, a GPU or a hosted reranker are the ways back to 250 ms.
- **Memory.** About 650 MiB more per API process. The chart's 512Mi API limit must rise to about 1.25Gi in slice 10, on a 4 GiB node shared with k3s, Postgres, Keycloak and the worker.
- **Image size.** About 136 MB more (878 MB total).
- **One request at a time.** Batches queue on the reranker thread. A timed-out batch keeps running in the background and delays the next request. Concurrent chat turns will time out sooner than single ones.
- **Instruction set.** The AVX2 build is portable but slower than the VNNI build on CPUs that have VNNI: 3.0 s against 5.1 s for 30 pairs here. Graviton (ARM) would need `model_qint8_arm64.onnx`.
- **tokenizers is held below 1.0.** 1.0.0 (2026-12-15) changed the API. It also pulls in `huggingface-hub` as a dependency, which the code never calls.

## Alternatives

- **`BAAI/bge-reranker-v2-m3`.** Multilingual and stronger, but 568M parameters: about 5 times slower on a CPU, over 2 GB of memory in fp32, and no official ONNX export.
- **`jinaai/jina-reranker-v2-base-multilingual`.** Its licence (CC-BY-NC) does not allow commercial use.
- **The model as a separate service** (Text Embeddings Inference or a small FastAPI). This isolates its memory and CPU but adds a deployment, a network hop and its own failure mode on a single node.
- **A hosted rerank API.** Fast and strong, but tenant text leaves the deployment, it needs a key, and it costs money.
- **No reranker.** The fused order alone. This stays the fallback, and slice 9 measures the difference.
