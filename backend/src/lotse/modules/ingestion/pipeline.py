"""The `ingest_document` job (spec section 8, steps 4 to 8).

Download the version's file, parse and chunk it in a child process, embed what is new and
store chunks batch by batch, then make the version current in one transaction.

At least once, and resumable: every embedded batch is committed with its version, so an
attempt cut off by a crash, a timeout or a lost lease leaves its work behind, and the next
attempt embeds only what is missing. Chunks whose hash this document already has (an
earlier version, or a repeated passage) reuse the stored embedding. Retrieval sees a
version only once it is current and the document is `ready`.
"""

import asyncio
import hashlib
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta
from uuid import UUID

from opentelemetry import trace

from lotse.core import spans, tracing
from lotse.core.jobs import HandlerSpec, JobContext
from lotse.core.storage import ObjectStore
from lotse.llm.embeddings import Embeddings
from lotse.modules.documents import service as documents
from lotse.modules.documents.schemas import MAX_FILE_BYTES
from lotse.modules.ingestion.chunk import Chunk
from lotse.modules.ingestion.parse import UnsupportedFile
from lotse.modules.ingestion.runner import parse_and_chunk

log = logging.getLogger(__name__)

INGEST_JOB = documents.INGEST_JOB
# One attempt may take this long. Progress survives a timeout, so the next attempt resumes.
INGEST_TIMEOUT = timedelta(minutes=20)
PARSE_TIMEOUT = timedelta(seconds=120)  # spec section 8: a malformed file cannot hold a worker
BATCH = 32  # chunks embedded and committed together

ParseAndChunk = Callable[[bytes, str], Awaitable[list[Chunk]]]


class IncompleteIngest(Exception):
    """Chunks went missing before the version could be made current. Retried."""


def handler(
    objects: ObjectStore, embeddings: Embeddings, parse: ParseAndChunk = parse_and_chunk
) -> HandlerSpec:
    async def run(ctx: JobContext) -> None:
        await ingest(ctx, objects, embeddings, parse)

    return HandlerSpec(run=run, timeout=INGEST_TIMEOUT)


async def ingest(
    ctx: JobContext, objects: ObjectStore, embeddings: Embeddings, parse: ParseAndChunk
) -> None:
    document_id = UUID(str(ctx.job.payload["document_id"]))
    version = int(ctx.job.payload["version"])
    fields = {"document_id": str(document_id), "version": version, "job_id": str(ctx.job.id)}
    attributes: spans.Attributes = {
        tracing.TENANT_ID: str(ctx.job.tenant_id),
        tracing.DOCUMENT_ID: str(document_id),
        tracing.DOCUMENT_VERSION: version,
    }
    try:
        with spans.span("ingest.document", attributes):
            await _ingest(ctx, objects, embeddings, parse, document_id, version, fields)
    except UnsupportedFile as exc:
        await _fail(ctx, document_id, str(exc))
        log.info("document failed", extra={**fields, "error": type(exc).__name__})
        raise
    except Exception as exc:
        if ctx.job.attempts >= ctx.job.max_attempts:
            # The queue will not try again: tell the uploader instead of leaving the
            # document `processing` for ever.
            await _fail(ctx, document_id, "ingestion could not finish; upload the file again")
            log.warning("document failed", extra={**fields, "error": type(exc).__name__})
        raise


async def _ingest(
    ctx: JobContext,
    objects: ObjectStore,
    embeddings: Embeddings,
    parse: ParseAndChunk,
    document_id: UUID,
    version: int,
    fields: dict[str, object],
) -> None:
    started = time.monotonic()
    async with ctx.tenant_session() as session:
        source = await documents.ingest_source(session, document_id, version)
    if source is None:
        trace.get_current_span().set_attribute(tracing.OUTCOME, "skipped")
        log.info("document ingest skipped", extra=fields)
        return

    data = await objects.get(ctx.job.tenant_id, source.s3_key, max_bytes=MAX_FILE_BYTES)
    if data is None:
        raise UnsupportedFile("the uploaded file is missing; upload it again")
    if hashlib.sha256(data).digest() != source.sha256:
        raise UnsupportedFile("the stored file does not match its upload; upload it again")

    with spans.span("ingest.parse") as parse_span:
        try:
            async with asyncio.timeout(PARSE_TIMEOUT.total_seconds()):
                chunks = await parse(data, source.mime)
        except TimeoutError:
            # Deterministic: the same file would run out of time again.
            raise UnsupportedFile("the file took too long to read") from None
        parse_span.set_attribute(tracing.INGEST_CHUNKS, len(chunks))
    if not chunks:
        raise UnsupportedFile("no text found in the file (scanned pages need OCR)")

    async with ctx.tenant_session() as session:
        stored, known = await documents.prepare_chunks(
            session, source, [c.content_hash for c in chunks]
        )
    missing = [c for c in chunks if c.ordinal not in stored]
    with spans.span("ingest.embed", {tracing.INGEST_CHUNKS: len(missing)}) as embed_span:
        embedded = await _embed_and_store(ctx, embeddings, source, missing, known)
        embed_span.set_attributes(
            {tracing.INGEST_EMBEDDED: embedded, tracing.INGEST_REUSED: len(missing) - embedded}
        )

    async with ctx.tenant_session() as session:
        outcome = await documents.finish_ingest(session, source, len(chunks))
    trace.get_current_span().set_attribute(tracing.OUTCOME, outcome)
    if outcome == "incomplete":
        # Another attempt changed this version's chunks meanwhile: try again later.
        raise IncompleteIngest(f"{len(chunks)} chunks expected")
    log.info(
        "document ingest finished",
        extra={
            **fields,
            "outcome": outcome,
            "chunks": len(chunks),
            "embedded": embedded,
            "reused": len(missing) - embedded,
            "already_stored": len(stored),
            "ms": round((time.monotonic() - started) * 1000),
        },
    )


async def _embed_and_store(
    ctx: JobContext,
    embeddings: Embeddings,
    source: documents.IngestSource,
    missing: list[Chunk],
    known: set[bytes],
) -> int:
    """Embeds the chunks not stored yet, batch by batch, each batch committed on its own.
    Returns how many texts were embedded; the rest reused a stored embedding."""
    embedded = 0
    for start in range(0, len(missing), BATCH):
        batch = missing[start : start + BATCH]
        # Embed each new hash once, even when a passage repeats inside the batch.
        texts = {c.content_hash: c.content for c in batch if c.content_hash not in known}
        vectors = dict(zip(texts, await embeddings.documents(list(texts.values())), strict=True))
        embedded += len(vectors)
        async with ctx.tenant_session() as session:
            await documents.add_chunks(
                session,
                source,
                [
                    documents.NewChunk(
                        c.ordinal,
                        c.heading_path,
                        c.content,
                        c.token_count,
                        c.content_hash,
                        vectors.get(c.content_hash),
                    )
                    for c in batch
                ],
            )
        known.update(vectors)
    return embedded


async def _fail(ctx: JobContext, document_id: UUID, reason: str) -> None:
    async with ctx.tenant_session() as session:
        await documents.fail_ingest(session, document_id, reason)
