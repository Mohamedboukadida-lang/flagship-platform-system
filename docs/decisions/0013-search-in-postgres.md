# 0013: Vector and full-text search in Postgres, fused by reciprocal rank

Status: accepted, 2026-12-26 (M2 slice 10). Records a choice made in the spec (section 1) and built in M1 slice 9 and M2 slice 5. The spec's ADR list numbers it 0006; this repository numbers ADRs in the order they were written.

## Decision

Chunks, their embeddings and their full-text index live in the `chunks` table of the one PostgreSQL database (migration `0002`):

| Part | How |
| --- | --- |
| Vectors | `embedding vector(768)` (pgvector, ADR 0005), HNSW index with cosine distance |
| Words | `tsv tsvector`, generated from the heading path and the content with the `simple` configuration (no stemming: documents mix German and English), GIN index |
| Query | One SQL statement (`documents.service._SEARCH`): the caller's readable collections (ADR 0006), the 30 nearest chunks and the 30 best `ts_rank_cd` matches, each limited to ready documents and their current version, fused by reciprocal rank with k = 60 |
| Modes | `keyword`, `vector` or `hybrid`; the reranker (ADR 0010) runs on the fused list |
| Filtered recall | `SET LOCAL hnsw.iterative_scan = strict_order`, so a small tenant next to a large one still gets its nearest rows through the approximate index |
| Query terms | Letters and digits only, joined with OR (`search_terms`), so user text cannot inject `tsquery` operators |

## Why

- **Tenancy holds by construction.** Chunks carry `tenant_id` under the same forced row-level security as every other table (ADR 0002). A separate vector store would need its own tenant filter on every call, kept in step with Postgres by hand, and one missed filter leaks another tenant's text.
- **One transaction, one source of truth.** Ingestion writes chunks and their vectors in the same transaction as the document's state, and a new version replaces the old one atomically (`current_version`). With a second store, every write is a dual write, and a crash between the two leaves search and database disagreeing.
- **Hybrid in one round trip.** Both rankers and the fusion run in one statement, under one snapshot, with the collection grants (ADR 0006) applied once.
- **Nothing more to run.** The demo node has 4 GiB (ADR 0004). Postgres is already there; a vector database or a search engine would be another service to fit, secure and back up.
- **The measured quality is enough at this scale.** The slice 9 baseline: recall at 6 of 0.99 for vector search alone and 0.95 for hybrid, MRR at 6 of 0.96 with the reranker (`evals/baselines/rag.md`).

## Costs of this choice

- The corpus in the baseline is small (117 sections). HNSW in Postgres holds millions of rows, but index builds and vacuum compete with the application for the one database's memory and I/O. Past that, partition `chunks` by tenant or move vectors out.
- `simple` means no stemming: "invoices" does not match "invoice" on the keyword side. Vector search covers most of that; the exact-term cases in the golden set (recall 0.98 in hybrid with rerank) depend on keyword matching and stay fine.
- `ts_rank_cd` is not BM25: no document-length normalisation or term rarity across the corpus. On this golden set keyword search alone has the lowest recall (0.80), and fusing it lowers recall against vector alone (0.99 to 0.95); the reranker recovers most of it. Whether hybrid earns its place is open until the paired comparison in M4.
- Iterative scans can read many index tuples for a tenant with few readable chunks; `hnsw.max_scan_tuples` (20,000 by default) bounds that, so such a member can still get fewer than k vector hits (`docs/pending.md`).

## Alternatives

- **A dedicated vector database (Qdrant, Weaviate, Pinecone).** Faster at very large scale and richer filters, but tenancy and grants become application filters on a second store, writes become dual writes, and there is one more service on the node or one more company holding tenant text.
- **OpenSearch or Elasticsearch for both sides.** Real BM25 and analyzers per language, but a JVM service needing more memory than the whole node has, and the same dual-write and tenancy problems.
- **Postgres with a BM25 extension (ParadeDB `pg_search`).** Better keyword ranking in the same database, but not in the `pgvector/pgvector` image or in RDS. Worth a measurement if keyword recall becomes the limit.
