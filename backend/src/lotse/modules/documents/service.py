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
from datetime import UTC, datetime, timedelta
from typing import Any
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
    DocumentRegistered,
    UploadOut,
)

log = logging.getLogger(__name__)

INGEST_JOB = "ingest_document"

# The access rule lives in one SQL function, collection_access (migration 0004), shared with
# retrieval. Its :user and :manage parameters come from _access().


def _access(principal: Principal) -> dict[str, Any]:
    return {"user": principal.user_id, "manage": "collections:manage" in principal.permissions}


def _document(row: Any, status: str | None = None) -> DocumentOut:
    return DocumentOut(
        id=row.id,
        collection_id=row.collection_id,
        title=row.title,
        status=status or row.status,
        current_version=row.current_version,
        created_at=row.created_at,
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
