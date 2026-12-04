# 0005: nomic-embed-text, 768 dimensions

Status: accepted, 2026-12-04 (M1 slice 2). Decided by the owner.

## Decision

Chunks are embedded with `nomic-embed-text` served by Ollama. The `chunks.embedding` column is `vector(768)` (migration `0002`).

## Why

- It is the spec's default, and 768 dimensions keep the HNSW index and each row small.
- It runs on a CPU, so the demo node and a laptop can embed without a GPU or a hosted API.
- Self-hosted means no document text leaves the platform, which fits the privacy promise.

## Alternatives

- A hosted EU endpoint (for example a 1024-dimension model): better quality on some benchmarks, but every upload sends text to a third party and costs money per token.
- A larger local model (1024 dimensions): slower on a CPU and a bigger index, for a gain the golden set (M2) has not shown yet.

## Consequences

The schema fixes the dimension: a vector of any other size is rejected by the database, and an isolation test checks that. Changing the model later means a new column or table, re-embedding every document, and an expand-then-contract migration. The `llm/` client (slice 7) reads the model name from settings, so the name and the column must change together.
