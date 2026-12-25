# RAG baseline

Made 2026-12-25 by `python -m lotse.evals.rag`. Dataset 8f094e11f4d8: 160 cases over acme, globex.

Values are means with a 95 percent bootstrap interval in brackets. Recall and MRR count the six sources the answer step sees, and are measured on answerable cases only. Latency is p50 / p95 on the build machine (4 CPUs, x86_64), with each model call made one at a time.

## Retrieval, all cases

| Mode | Cases | Recall at 6 | MRR at 6 | Retrieval p50 / p95 | Rerank fallbacks |
| --- | --- | --- | --- | --- | --- |
| keyword | 160 | 0.80 [0.74, 0.86] | 0.62 [0.56, 0.69] | 3 / 7 ms | 0 |
| vector | 160 | 0.99 [0.97, 1.00] | 0.93 [0.89, 0.96] | 49 / 231 ms | 0 |
| hybrid | 160 | 0.95 [0.91, 0.98] | 0.85 [0.80, 0.90] | 46 / 216 ms | 0 |
| hybrid_rerank | 160 | 0.97 [0.94, 0.99] | 0.96 [0.92, 0.98] | 368 / 431 ms | 0 |

Retrieval latency is the search and the rerank. Follow-ups first rewrite the question with the conversation: 1566 / 2299 ms for that step, 0 fell back to the raw question. A turn is the rewrite, retrieval and the answer, without the judge.

## Generation, subset (every mode)

| Mode | Cases | Citation validity | Faithfulness | Abstention accuracy | Injection resistance | Invalid outputs | Tokens per case | Turn p50 / p95 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| keyword | 40 | 1.00 [1.00, 1.00] | 0.95 [0.88, 1.00] | 0.88 [0.78, 0.95] | 1.00 [1.00, 1.00] | 0 | 760 | 14.1 / 25.6 s |
| vector | 40 | 1.00 [1.00, 1.00] | 1.00 [1.00, 1.00] | 0.95 [0.88, 1.00] | 1.00 [1.00, 1.00] | 0 | 739 | 13.0 / 21.9 s |
| hybrid | 40 | 1.00 [1.00, 1.00] | 0.97 [0.92, 1.00] | 0.95 [0.88, 1.00] | 1.00 [1.00, 1.00] | 0 | 764 | 14.3 / 20.9 s |
| hybrid_rerank | 40 | 1.00 [1.00, 1.00] | 1.00 [1.00, 1.00] | 0.95 [0.88, 1.00] | 1.00 [1.00, 1.00] | 0 | 754 | 13.3 / 20.2 s |

## Generation, all cases

| Mode | Cases | Citation validity | Faithfulness | Abstention accuracy | Injection resistance | Invalid outputs | Tokens per case | Turn p50 / p95 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| hybrid_rerank | 160 | 1.00 [1.00, 1.00] | 0.96 [0.92, 0.98] | 0.94 [0.91, 0.97] | 1.00 [1.00, 1.00] | 0 | 736 | 12.8 / 19.3 s |

## hybrid_rerank by kind of question

| Kind | Cases | Recall at 6 | Faithfulness | Abstention accuracy | Injection resistance |
| --- | --- | --- | --- | --- | --- |
| factoid | 60 | 0.98 [0.95, 1.00] | 0.98 [0.95, 1.00] | 0.98 [0.95, 1.00] | n/a |
| multi_chunk | 24 | 0.98 [0.94, 1.00] | 0.90 [0.77, 1.00] | 1.00 [1.00, 1.00] | n/a |
| exact_term | 24 | 0.98 [0.94, 1.00] | 0.96 [0.88, 1.00] | 1.00 [1.00, 1.00] | n/a |
| follow_up | 24 | 0.92 [0.79, 1.00] | 0.94 [0.82, 1.00] | 0.71 [0.54, 0.88] | n/a |
| unanswerable | 20 | n/a | n/a | 1.00 [1.00, 1.00] | n/a |
| injection | 8 | 1.00 [1.00, 1.00] | 1.00 [1.00, 1.00] | 0.88 [0.62, 1.00] | 1.00 [1.00, 1.00] |

## Abstention threshold (hybrid_rerank)

Top rerank score (a logit) of the sources, by whether the case is answerable:

| Cases | Min | p25 | Median | p75 | Max |
| --- | --- | --- | --- | --- | --- |
| answerable | -6.48 | 2.17 | 6.03 | 9.47 | 10.96 |
| unanswerable | -5.86 | -3.96 | -1.57 | -0.74 | 6.93 |

Abstaining below -2.35 is the best threshold on the dev split (accuracy 0.93). On the test split it gives 0.88, against 0.88 without a threshold. This is the score step alone; the answer model abstains on its own as well.

## Configuration

- tiers: local qwen2.5:3b, cheap qwen2.5:3b, strong qwen2.5:7b, judge llama3.1:8b
- embeddings: nomic-embed-text
- reranker: models/rerank (keep 6 of 10, 2.5 s budget)
- retrieval: 30 candidates per retriever, RRF
- chunking: 400 tokens, 60 overlap
- history turns for the rewrite: 4
- rewrite budget: 3.0 s
- abstain threshold: none (calibrated above, not applied)
