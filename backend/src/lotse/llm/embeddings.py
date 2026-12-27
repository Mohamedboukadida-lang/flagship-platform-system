"""Embeddings for chunks and queries (spec section 9, tier `embed`; ADR 0005).

Callers say what a text is (a document chunk or a search query), never which model embeds
it. Model, task prefixes and batch size come from settings; every vector is checked against
the `chunks.embedding` column before it is returned.
"""

import math
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager

from lotse.core import spans, tracing
from lotse.llm.client import EmbeddingClient, OpenAICompatibleClient, ProviderError
from lotse.settings import Settings

EMBEDDING_DIMENSIONS = 768  # chunks.embedding is vector(768), migration 0002


class Embeddings:
    def __init__(
        self,
        client: EmbeddingClient,
        *,
        model: str,
        document_prefix: str = "",
        query_prefix: str = "",
        batch_size: int = 32,
        dimensions: int = EMBEDDING_DIMENSIONS,
    ) -> None:
        self._client = client
        self._model = model
        self._document_prefix, self._query_prefix = document_prefix, query_prefix
        self._batch_size, self._dimensions = batch_size, dimensions

    async def documents(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector per chunk text, in order, embedded in batches."""
        return await self._embed([self._document_prefix + text for text in texts])

    async def query(self, text: str) -> list[float]:
        [vector] = await self._embed([self._query_prefix + text])
        return vector

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        attributes: spans.Attributes = {
            tracing.GEN_AI_OPERATION: "embeddings",
            tracing.GEN_AI_REQUEST_MODEL: self._model,
            tracing.EMBED_TEXTS: len(texts),
        }
        with spans.span("llm.embed", attributes):
            return await self._embed_batches(texts)

    async def _embed_batches(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = texts[start : start + self._batch_size]
            result = await self._client.embed(self._model, batch)
            if len(result) != len(batch):
                raise ProviderError(
                    f"{self._model} returned {len(result)} vectors for {len(batch)} texts"
                )
            for vector in result:
                self._check(vector)
            vectors.extend(result)
        return vectors

    def _check(self, vector: list[float]) -> None:
        if len(vector) != self._dimensions:
            raise ProviderError(
                f"{self._model} returned {len(vector)} dimensions, the index needs "
                f"{self._dimensions}"
            )
        if not all(math.isfinite(x) for x in vector) or not any(vector):
            # A zero or non-finite vector has no cosine distance: it would poison the index.
            raise ProviderError(f"{self._model} returned an unusable vector")


@asynccontextmanager
async def open_embeddings(settings: Settings) -> AsyncIterator[Embeddings]:
    """Embeddings against the configured endpoint; the connection pool closes on exit."""
    async with OpenAICompatibleClient(
        settings.embed_base_url,
        api_key=settings.embed_api_key,
        timeout=settings.embed_timeout_seconds,
    ) as client:
        yield Embeddings(
            client,
            model=settings.embed_model,
            document_prefix=settings.embed_document_prefix,
            query_prefix=settings.embed_query_prefix,
            batch_size=settings.embed_batch_size,
        )
