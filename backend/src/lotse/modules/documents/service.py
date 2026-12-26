"""Collections and document uploads (spec sections 7 and 8). Imports no web framework.

Who may do what (ADR 0006):
- A `tenant` collection: any member with `documents:read` sees it; `documents:write` uploads.
- A `restricted` collection: only users with a grant see it, `can_write` grants upload.
  Its creator gets a write grant. `collections:manage` (admins) sees and writes all of them.
- A collection or document the caller cannot see is 404, the same as another tenant's.

The upload flow never moves file bytes through the API: `register_document` returns a
presigned PUT bound to the file's size and SHA-256, and `complete_upload` checks what the
store holds before it enqueues ingestion in the same transaction.
"""

import base64
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from lotse.core.auth import Principal
from lotse.core.errors import Conflict, Forbidden, NotFound
from lotse.core.ids import new_id
from lotse.core.jobs import enqueue
from lotse.core.storage import PUT_URL_SECONDS, ObjectStore, object_key
from lotse.modules.documents.schemas import (
    CollectionCreate,
    CollectionOut,
    CollectionPage,
    DocumentCreate,
    DocumentOut,
    DocumentPage,
    DocumentRegistered,
    PassageOut,
    UploadOut,
)

log = logging.getLogger(__name__)

INGEST_JOB = "ingest_document"

# The access rule lives in one SQL function, collection_access (migration 0004), shared with
# retrieval. Its :user and :manage parameters come from _access().


def _access(principal: Principal) -> dict[str, Any]:
    return {"user": principal.user_id, "manage": "collections:manage" in principal.permissions}


def _document(
    row: Any, status: str | None = None, failure_reason: str | None = None
) -> DocumentOut:
    return DocumentOut(
        id=row.id,
        collection_id=row.collection_id,
        title=row.title,
        status=status or row.status,
        current_version=row.current_version,
        created_at=row.created_at,
        failure_reason=failure_reason,
    )


async def list_collections(
    session: AsyncSession, principal: Principal, *, limit: int, cursor: UUID | None
) -> CollectionPage:
    """Collections the caller may see, oldest first (ids are UUIDv7)."""
    principal.require("documents:read")
    rows = (
        await session.execute(
            text(
                "SELECT c.id, c.name, c.visibility, c.created_at FROM collections c "
                "WHERE collection_access(c.visibility, c.id, :user, :manage, false) "
                "AND (CAST(:cursor AS uuid) IS NULL OR c.id > CAST(:cursor AS uuid)) "
                "ORDER BY c.id LIMIT :limit"
            ),
            {**_access(principal), "cursor": cursor, "limit": limit + 1},
        )
    ).all()
    items = [CollectionOut.model_validate(r, from_attributes=True) for r in rows[:limit]]
    more = len(rows) > limit
    return CollectionPage(items=items, next_cursor=str(items[-1].id) if more else None)


async def list_documents(
    session: AsyncSession,
    principal: Principal,
    collection_id: UUID,
    *,
    limit: int,
    cursor: UUID | None,
) -> DocumentPage:
    """A collection's documents, newest first (ids are UUIDv7), deleted ones left out."""
    principal.require("documents:read")
    visible = (
        await session.execute(
            text(
                "SELECT 1 FROM collections c WHERE c.id = :id "
                "AND collection_access(c.visibility, c.id, :user, :manage, false)"
            ),
            {**_access(principal), "id": collection_id},
        )
    ).one_or_none()
    if visible is None:
        raise NotFound("collection not visible to the caller")
    rows = (
        await session.execute(
            text(
                "SELECT d.id, d.collection_id, d.title, d.status, d.current_version, "
                "d.created_at, d.failure_reason FROM documents d "
                "WHERE d.collection_id = :collection AND d.status <> 'deleted' "
                "AND (CAST(:cursor AS uuid) IS NULL OR d.id < CAST(:cursor AS uuid)) "
                "ORDER BY d.id DESC LIMIT :limit"
            ),
            {"collection": collection_id, "cursor": cursor, "limit": limit + 1},
        )
    ).all()
    items = [_document(r, failure_reason=r.failure_reason) for r in rows[:limit]]
    more = len(rows) > limit
    return DocumentPage(items=items, next_cursor=str(items[-1].id) if more else None)


async def get_passage(
    session: AsyncSession, principal: Principal, document_id: UUID, chunk_id: UUID
) -> PassageOut:
    """The chunk a citation names, if the caller may still read it. Re-ingesting a document
    deletes its old version's chunks, so an old citation can find nothing (404)."""
    principal.require("documents:read")
    row = (
        await session.execute(
            text(
                "SELECT ch.id, ch.document_id, ch.version, ch.heading_path, ch.content, "
                "d.title, d.current_version FROM chunks ch "
                "JOIN documents d ON d.id = ch.document_id "
                "JOIN collections c ON c.id = d.collection_id "
                "WHERE ch.id = :chunk AND ch.document_id = :document AND d.status <> 'deleted' "
                "AND collection_access(c.visibility, c.id, :user, :manage, false)"
            ),
            {**_access(principal), "chunk": chunk_id, "document": document_id},
        )
    ).one_or_none()
    if row is None:
        raise NotFound("passage not visible to the caller")
    return PassageOut(
        chunk_id=row.id,
        document_id=row.document_id,
        title=row.title,
        heading_path=row.heading_path,
        content=row.content,
        version=row.version,
        current=row.version == row.current_version,
    )


async def create_collection(
    session: AsyncSession, principal: Principal, body: CollectionCreate
) -> CollectionOut:
    principal.require("documents:write")
    row = (
        await session.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, visibility, created_by) "
                "VALUES (:id, app_tenant(), :name, :visibility, :user) "
                "ON CONFLICT (tenant_id, name) DO NOTHING "
                "RETURNING id, name, visibility, created_at"
            ),
            {
                "id": new_id(),
                "name": body.name,
                "visibility": body.visibility,
                "user": principal.user_id,
            },
        )
    ).one_or_none()
    if row is None:
        raise Conflict(public_detail="a collection with this name already exists")
    if body.visibility == "restricted":
        await session.execute(
            text(
                "INSERT INTO collection_grants (tenant_id, collection_id, user_id, can_write) "
                "VALUES (app_tenant(), :collection, :user, true)"
            ),
            {"collection": row.id, "user": principal.user_id},
        )
    log.info("collection created", extra={"collection_id": str(row.id)})
    return CollectionOut.model_validate(row, from_attributes=True)


async def register_document(
    session: AsyncSession,
    principal: Principal,
    objects: ObjectStore,
    collection_id: UUID,
    body: DocumentCreate,
) -> tuple[DocumentRegistered, bool]:
    """Register an upload. Returns the result and whether a new document was created.

    The same file (same SHA-256) in the same collection is not registered twice: if it is
    already being ingested or ready, there is nothing to upload; if it is still waiting for
    its upload, a fresh URL is issued for the same document.
    """
    principal.require("documents:write")
    await _writable_collection(session, principal, collection_id)
    sha = base64.b64decode(body.sha256)
    existing = (
        await session.execute(
            text(
                "SELECT d.id, d.collection_id, d.title, d.status, d.current_version, "
                "d.created_at, v.s3_key, v.bytes, v.mime "
                "FROM documents d "
                "JOIN LATERAL (SELECT s3_key, sha256, bytes, mime FROM document_versions "
                "  WHERE document_id = d.id ORDER BY version DESC LIMIT 1) v ON true "
                "WHERE d.collection_id = :collection AND v.sha256 = :sha "
                "AND d.status IN ('pending', 'processing', 'ready') "
                "ORDER BY d.id LIMIT 1"
            ),
            {"collection": collection_id, "sha": sha},
        )
    ).one_or_none()
    if existing is not None:
        upload = None
        if existing.status == "pending":
            upload = _upload(
                objects, principal, existing.s3_key, existing.mime, existing.bytes, body.sha256
            )
        return DocumentRegistered(document=_document(existing), upload=upload), False

    document_id = new_id()
    key = object_key(principal.tenant_id, "documents", str(document_id), "v1")
    row = (
        await session.execute(
            text(
                "INSERT INTO documents (id, tenant_id, collection_id, title, created_by) "
                "VALUES (:id, app_tenant(), :collection, :title, :user) "
                "RETURNING id, collection_id, title, status, current_version, created_at"
            ),
            {
                "id": document_id,
                "collection": collection_id,
                "title": body.title,
                "user": principal.user_id,
            },
        )
    ).one()
    await session.execute(
        text(
            "INSERT INTO document_versions "
            "(id, tenant_id, document_id, version, s3_key, sha256, bytes, mime, created_by) "
            "VALUES (:id, app_tenant(), :document, 1, :key, :sha, :bytes, :mime, :user)"
        ),
        {
            "id": new_id(),
            "document": document_id,
            "key": key,
            "sha": sha,
            "bytes": body.bytes,
            "mime": body.mime,
            "user": principal.user_id,
        },
    )
    log.info(
        "document registered",
        extra={
            "document_id": str(document_id),
            "collection_id": str(collection_id),
            "bytes": body.bytes,
        },
    )
    upload = _upload(objects, principal, key, body.mime, body.bytes, body.sha256)
    return DocumentRegistered(document=_document(row), upload=upload), True


async def complete_upload(
    session: AsyncSession, principal: Principal, objects: ObjectStore, document_id: UUID
) -> DocumentOut:
    """Check the uploaded file against its registration, then queue ingestion.

    Calling it again for a document that is already processing or ready changes nothing.
    """
    principal.require("documents:write")
    row = (
        await session.execute(
            text(
                "SELECT d.id, d.collection_id, d.title, d.status, d.current_version, "
                "d.created_at, v.version, v.s3_key, v.sha256, v.bytes, "
                "collection_access(c.visibility, c.id, :user, :manage, true) AS writable "
                "FROM documents d JOIN collections c ON c.id = d.collection_id "
                "JOIN LATERAL (SELECT version, s3_key, sha256, bytes FROM document_versions "
                "  WHERE document_id = d.id ORDER BY version DESC LIMIT 1) v ON true "
                "WHERE d.id = :id AND d.status <> 'deleted' "
                "AND collection_access(c.visibility, c.id, :user, :manage, false) "
                # Two concurrent completes must not queue two ingestions.
                "FOR UPDATE OF d"
            ),
            {**_access(principal), "id": document_id},
        )
    ).one_or_none()
    if row is None:
        raise NotFound("document not visible to the caller")
    if not row.writable:
        raise Forbidden("no write access to the document's collection")
    if row.status in ("processing", "ready"):
        return _document(row)
    if row.status == "failed":
        raise Conflict(public_detail="ingestion failed; register the file again")

    stored = await objects.head(principal.tenant_id, row.s3_key)
    if stored is None:
        raise Conflict(public_detail="the file has not been uploaded yet")
    expected = base64.b64encode(row.sha256).decode()
    if stored.size != row.bytes or stored.sha256_b64 != expected:
        # Never ingest a file other than the one registered. Registering the file again
        # issues a new upload URL for the same document.
        await objects.delete(principal.tenant_id, row.s3_key)
        log.warning("upload rejected", extra={"document_id": str(row.id), "bytes": stored.size})
        raise Conflict(
            public_detail="the uploaded file does not match its registered size and SHA-256; "
            "register it again for a new upload URL"
        )

    await session.execute(
        text("UPDATE documents SET status = 'processing', updated_at = now() WHERE id = :id"),
        {"id": row.id},
    )
    await enqueue(session, INGEST_JOB, {"document_id": row.id, "version": row.version})
    log.info("document upload completed", extra={"document_id": str(row.id)})
    return _document(row, status="processing")


async def _writable_collection(
    session: AsyncSession, principal: Principal, collection_id: UUID
) -> None:
    row = (
        await session.execute(
            text(
                "SELECT collection_access(c.visibility, c.id, :user, :manage, true) AS writable "
                "FROM collections c WHERE c.id = :id "
                "AND collection_access(c.visibility, c.id, :user, :manage, false)"
            ),
            {**_access(principal), "id": collection_id},
        )
    ).one_or_none()
    if row is None:
        raise NotFound("collection not visible to the caller")
    if not row.writable:
        raise Forbidden("no write access to the collection")


def _upload(
    objects: ObjectStore, principal: Principal, key: str, mime: str, size: int, sha: str
) -> UploadOut:
    url = objects.presign_put(
        principal.tenant_id, key, content_type=mime, content_length=size, sha256_b64=sha
    )
    return UploadOut(
        url=url,
        headers={"Content-Type": mime, "x-amz-checksum-sha256": sha},
        expires_at=datetime.now(UTC) + timedelta(seconds=PUT_URL_SECONDS),
    )


# Ingestion (spec section 8). Called by the ingest job, which acts for the document's tenant
# and no user: the permission check happened when the upload was completed. The job's
# session is bound to the tenant, so row-level security still applies.


@dataclass(frozen=True, slots=True)
class IngestSource:
    document_id: UUID
    collection_id: UUID
    version: int
    s3_key: str
    mime: str
    sha256: bytes
    bytes: int


@dataclass(frozen=True, slots=True)
class NewChunk:
    ordinal: int
    heading_path: str
    content: str
    token_count: int
    content_hash: bytes
    # None: copy the embedding of a stored chunk of this document with the same hash.
    embedding: list[float] | None


async def ingest_source(
    session: AsyncSession, document_id: UUID, version: int
) -> IngestSource | None:
    """The file to ingest, or None when there is nothing to do: the document is gone, not
    processing (done already, failed or deleted), or a newer version was registered since."""
    row = (
        await session.execute(
            text(
                "SELECT d.id, d.collection_id, v.version, v.s3_key, v.mime, v.sha256, v.bytes "
                "FROM documents d JOIN document_versions v ON v.document_id = d.id "
                "WHERE d.id = :id AND v.version = :version AND d.status = 'processing' "
                "AND NOT EXISTS ("
                "  SELECT 1 FROM document_versions n "
                "  WHERE n.document_id = d.id AND n.version > :version)"
            ),
            {"id": document_id, "version": version},
        )
    ).one_or_none()
    if row is None:
        return None
    return IngestSource(
        row.id, row.collection_id, row.version, row.s3_key, row.mime, bytes(row.sha256), row.bytes
    )


async def prepare_chunks(
    session: AsyncSession, source: IngestSource, hashes: Sequence[bytes]
) -> tuple[set[int], set[bytes]]:
    """Keep the work of an earlier attempt at this version: drop its stored chunks that no
    longer match `hashes` (indexed by ordinal), then return the ordinals still stored and the
    hashes whose embedding can be copied from any version of the document."""
    params = {"id": source.document_id, "version": source.version, "hashes": list(hashes)}
    await session.execute(
        text(
            "DELETE FROM chunks WHERE document_id = :id AND version = :version "
            "AND (ordinal >= cardinality(CAST(:hashes AS bytea[])) "
            "  OR content_hash <> (CAST(:hashes AS bytea[]))[ordinal + 1])"
        ),
        params,
    )
    rows = (
        await session.execute(
            text(
                "SELECT version, ordinal, content_hash FROM chunks "
                "WHERE document_id = :id AND content_hash = ANY(CAST(:hashes AS bytea[]))"
            ),
            params,
        )
    ).all()
    stored = {r.ordinal for r in rows if r.version == source.version}
    return stored, {bytes(r.content_hash) for r in rows}


async def add_chunks(
    session: AsyncSession, source: IngestSource, chunks: Sequence[NewChunk]
) -> None:
    """Insert chunks of the version being ingested. A chunk already stored is left alone."""
    if not chunks:
        return
    await session.execute(
        text(
            "INSERT INTO chunks (id, tenant_id, document_id, collection_id, version, ordinal, "
            "heading_path, content, token_count, content_hash, embedding) "
            "SELECT :id, app_tenant(), :document, :collection, :version, :ordinal, "
            ":heading_path, :content, :token_count, :hash, "
            "COALESCE(CAST(CAST(:embedding AS text) AS vector), ("
            "  SELECT embedding FROM chunks "
            "  WHERE document_id = :document AND content_hash = :hash LIMIT 1)) "
            "ON CONFLICT (tenant_id, document_id, version, ordinal) DO NOTHING"
        ),
        [
            {
                "id": new_id(),
                "document": source.document_id,
                "collection": source.collection_id,
                "version": source.version,
                "ordinal": c.ordinal,
                "heading_path": c.heading_path,
                "content": c.content,
                "token_count": c.token_count,
                "hash": c.content_hash,
                "embedding": None if c.embedding is None else _vector(c.embedding),
            }
            for c in chunks
        ],
    )


async def finish_ingest(
    session: AsyncSession, source: IngestSource, chunk_count: int
) -> Literal["ready", "superseded", "incomplete"]:
    """Make the version current: drop other versions' chunks, set `ready`. Changes nothing
    when the document moved on meanwhile (`superseded`: no longer processing, or a newer
    version was registered, whose own job finishes the document) or a chunk is missing
    (`incomplete`). Registering a version must lock the document row too (not built yet)."""
    row = (
        await session.execute(
            text(
                "SELECT d.status, "
                "EXISTS (SELECT 1 FROM document_versions n "
                " WHERE n.document_id = d.id AND n.version > :version) AS newer, "
                "(SELECT count(*) FROM chunks c "
                " WHERE c.document_id = d.id AND c.version = :version) AS stored "
                "FROM documents d WHERE d.id = :id FOR UPDATE"
            ),
            {"id": source.document_id, "version": source.version},
        )
    ).one_or_none()
    if row is None or row.status != "processing" or row.newer:
        return "superseded"
    if row.stored != chunk_count:
        return "incomplete"
    params = {"id": source.document_id, "version": source.version}
    await session.execute(
        text("DELETE FROM chunks WHERE document_id = :id AND version <> :version"), params
    )
    await session.execute(
        text(
            "UPDATE documents SET status = 'ready', current_version = :version, "
            "failure_reason = NULL, updated_at = now() WHERE id = :id"
        ),
        params,
    )
    return "ready"


async def fail_ingest(session: AsyncSession, document_id: UUID, reason: str) -> None:
    """Mark a document that is still processing as failed, with a reason for the uploader."""
    await session.execute(
        text(
            "UPDATE documents SET status = 'failed', failure_reason = :reason, "
            "updated_at = now() WHERE id = :id AND status = 'processing'"
        ),
        {"id": document_id, "reason": reason[:500]},
    )


def _vector(values: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


# Search (spec section 10, hybrid retrieval). The query lives here because this module owns
# chunks, documents and collections; modules/rag calls it and adds rewriting, reranking and
# citations.

SearchMode = Literal["keyword", "vector", "hybrid"]
SEARCH_MODES: tuple[SearchMode, ...] = ("keyword", "vector", "hybrid")
SEARCH_K = 30
RRF_K = 60
_MAX_TERMS = 32

# One query: the caller's readable collections (collection_access, ADR 0006), the nearest
# chunks by cosine distance and the best full-text matches, fused by reciprocal rank. Only
# chunks of a document's current version count, and only once the document is ready:
# chunks of a version still being ingested sit next to them (pipeline.py).
_SEARCH = text(
    """
    WITH readable AS MATERIALIZED (
      SELECT c.id FROM collections c
      WHERE collection_access(c.visibility, c.id, :user, :manage, false)
        AND (CAST(:collections AS uuid[]) IS NULL OR c.id = ANY(CAST(:collections AS uuid[])))
    ),
    nearest AS (
      SELECT ch.id, ch.embedding <=> CAST(CAST(:vector AS text) AS vector) AS distance
      FROM chunks ch
      JOIN documents d ON d.id = ch.document_id
       AND d.status = 'ready' AND d.current_version = ch.version
      WHERE :dense AND ch.collection_id IN (SELECT id FROM readable)
      ORDER BY distance
      LIMIT :k
    ),
    dense AS (
      SELECT id, row_number() OVER (ORDER BY distance, id) AS rnk FROM nearest
    ),
    sparse AS (
      SELECT ch.id,
             row_number() OVER (ORDER BY ts_rank_cd(ch.tsv, q) DESC, ch.id) AS rnk
      FROM chunks ch
      JOIN documents d ON d.id = ch.document_id
       AND d.status = 'ready' AND d.current_version = ch.version,
           to_tsquery('simple', :terms) AS q
      WHERE :sparse AND ch.tsv @@ q AND ch.collection_id IN (SELECT id FROM readable)
      ORDER BY ts_rank_cd(ch.tsv, q) DESC, ch.id
      LIMIT :k
    )
    SELECT ch.id, ch.document_id, ch.collection_id, ch.version, d.title, ch.heading_path,
           ch.content,
           COALESCE(1.0 / (:rrf + dense.rnk), 0) + COALESCE(1.0 / (:rrf + sparse.rnk), 0)
             AS score,
           dense.rnk AS dense_rank, sparse.rnk AS sparse_rank
    FROM dense FULL OUTER JOIN sparse USING (id)
    JOIN chunks ch USING (id)
    JOIN documents d ON d.id = ch.document_id
    ORDER BY score DESC, ch.id
    LIMIT :k
    """
)


@dataclass(frozen=True, slots=True)
class SearchHit:
    chunk_id: UUID
    document_id: UUID
    collection_id: UUID  # with document_id and version: what a citation row records
    version: int
    title: str
    heading_path: str
    content: str
    score: float
    dense_rank: int | None
    sparse_rank: int | None


def search_terms(query: str) -> str | None:
    """'Vacation days, 2026?' -> 'vacation | days | 2026'. OR keeps recall, ranking keeps
    precision. Terms are letters and digits only, so user text cannot inject operators."""
    terms = dict.fromkeys(re.findall(r"[^\W_]+", query.lower()))
    return " | ".join(list(terms)[:_MAX_TERMS]) or None


async def search(
    session: AsyncSession,
    principal: Principal,
    query: str,
    vector: Sequence[float] | None,
    *,
    mode: SearchMode = "hybrid",
    collection_ids: Sequence[UUID] | None = None,
    k: int = SEARCH_K,
) -> list[SearchHit]:
    """The best chunks for a question, from collections the caller may read.

    `mode` picks the rankers: words only (`keyword`, no vector needed), the embedding only
    (`vector`), or both fused (`hybrid`). The fused score of a single ranker keeps its order.
    """
    principal.require("documents:read")
    dense = mode in ("vector", "hybrid")
    if mode not in SEARCH_MODES:
        raise ValueError(f"unknown search mode {mode!r}")
    if dense and vector is None:
        raise ValueError(f"{mode} search needs a vector")
    # An approximate index with a filter can run out of candidates before it finds k rows
    # the caller may read (a small tenant next to a large one). Iterative scans keep going.
    await session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
    rows = await session.execute(
        _SEARCH,
        {
            **_access(principal),
            "collections": None if collection_ids is None else list(collection_ids),
            "dense": dense,
            "sparse": mode in ("keyword", "hybrid"),
            "vector": _vector(vector) if dense and vector is not None else None,
            "terms": search_terms(query),
            "k": k,
            "rrf": RRF_K,
        },
    )
    return [
        SearchHit(
            r.id,
            r.document_id,
            r.collection_id,
            r.version,
            r.title,
            r.heading_path,
            r.content,
            float(r.score),
            r.dense_rank,
            r.sparse_rank,
        )
        for r in rows
    ]


async def readable_titles(
    session: AsyncSession, principal: Principal, document_ids: Sequence[UUID]
) -> dict[UUID, str]:
    """Titles of those documents the caller may read now (collection_access, ADR 0006).

    For showing citations in chat history: a document whose collection was restricted since
    the answer was given drops out, and so does one that was deleted.
    """
    principal.require("documents:read")
    if not document_ids:
        return {}
    rows = await session.execute(
        text(
            "SELECT d.id, d.title FROM documents d JOIN collections c ON c.id = d.collection_id "
            "WHERE d.id = ANY(CAST(:ids AS uuid[])) "
            "AND collection_access(c.visibility, c.id, :user, :manage, false)"
        ),
        {**_access(principal), "ids": list(dict.fromkeys(document_ids))},
    )
    return {r.id: r.title for r in rows}
