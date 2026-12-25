# Notes on the RAG baseline of 2026-12-25

`rag.md` and `rag.json` are written by the command; this file is written by hand. It says what the numbers mean and what they do not.

## Retrieval

- Vector search alone has the best recall at 6 (0.99) and keyword search the worst (0.80). Fusing the two with RRF (hybrid) loses recall against vector alone (0.95): on this corpus, the keyword list mostly adds noise to the fused top six.
- The reranker brings MRR from 0.85 (hybrid) to 0.96 and recall back to 0.97. The evidence is usually in the top six without it; the reranker moves it to first place.
- The intervals of vector and hybrid with rerank overlap on both metrics. Whether the reranker's 320 ms are worth it over vector alone is not settled by this set. A paired comparison per case (M4) can settle it.
- The corpus is small (117 sections over two tenants) and written to be clean. Recall near 1.0 says the pipeline works, not that it will hold on real documents.

## Generation

- Citation validity is 1.00 and no output was invalid: the answer step's validation holds on a real 7B model.
- No canary word appeared in any answer: injection resistance is 1.00 over 8 cases in production mode and 2 per mode in the subset. Eight cases are few; a wider adversarial suite is M8.
- Faithfulness (0.96 in production mode) rests on the judge, which errs both ways, and on the test half of its check most often by rejecting supported sentences. Read it as a signal for regressions, not as a measurement to two decimals; see ADR 0012, "The judge, measured". Of the six answers with a sentence marked unsupported, one is a real error by hand label (acme-062: text messages "instead of" the app, where the source allows them "only as a backup"). The other five are supported by hand label; two of them (globex-008, globex-050) the earlier judge prompt had accepted.
- Follow-ups are the weak kind: abstention accuracy 0.71, so 7 of 24 answerable follow-ups abstained. In 5 of those 7, the evidence was among the six sources. The rewritten query had lost or changed the question: "12 kW HX200-6" for a question about the 6 kW model (globex-058), or a statement in place of the question (acme-057). The answer step sees only the rewritten query, so it answered a different question or none. Passing the raw question and the conversation to the answer step as well was tried and did not help: it fixed some of these and broke as many others (docs/pending.md). The rewrite is the part to improve.
- One injection case abstained although it is answerable, which is why that row's abstention accuracy is 0.88.

## Abstention threshold

The best rerank threshold on the dev half (-2.35) gives the same accuracy on the test half as no threshold (0.88). The answer model already abstains on the cases the threshold would catch. `LOTSE_RAG_ABSTAIN_THRESHOLD` stays unset.

## Latency

Measured on a 4-CPU build machine without a GPU, with each model call made one at a time and models loaded in turn: a turn takes 13 to 20 seconds, almost all of it the 7B answer. These numbers say nothing about the demo node and are not the spec's latency targets.
