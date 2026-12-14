"""Isolation of the document tables (migration 0002), as the runtime role lotse_app.

Each tenant gets the same chain of rows: collection, grant, document, version, chunk.
Every row is written through a tenant session, so the setup itself proves the app role
can write its own tenant's rows.
"""

from dataclasses import dataclass
from hashlib import sha256
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core import db
from lotse.core.ids import new_id

from ..conftest import World

TABLES = ["collections", "collection_grants", "documents", "document_versions", "chunks"]
DIMENSIONS = 768


def vector(value: float, dimensions: int = DIMENSIONS) -> str:
    return "[" + ",".join([str(value)] * dimensions) + "]"


@dataclass
class Chain:
    tenant: UUID
    user: UUID
    collection: UUID
    document: UUID
    version_id: UUID
    chunk: UUID

    def params(self) -> dict[str, Any]:
        return {
            "tenant": self.tenant,
            "user": self.user,
            "collection": self.collection,
            "document": self.document,
            "version_id": self.version_id,
            "chunk": self.chunk,
            "key": f"tenants/{self.tenant}/documents/{self.document}/v1",
            "sha": sha256(str(self.document).encode()).digest(),
            "embedding": vector(0.1),
        }


# One row per table, in dependency order, from a chain's parameters.
INSERTS = {
    "collections": (
        "INSERT INTO collections (id, tenant_id, name, created_by) "
        "VALUES (:collection, :tenant, 'Handbook', :user)"
    ),
    "collection_grants": (
        "INSERT INTO collection_grants (tenant_id, collection_id, user_id, can_write) "
        "VALUES (:tenant, :collection, :user, true)"
    ),
    "documents": (
        "INSERT INTO documents (id, tenant_id, collection_id, title, created_by) "
        "VALUES (:document, :tenant, :collection, 'Leave policy', :user)"
    ),
    "document_versions": (
        "INSERT INTO document_versions "
        "(id, tenant_id, document_id, version, s3_key, sha256, bytes, mime, created_by) "
        "VALUES (:version_id, :tenant, :document, 1, :key, :sha, 1024, 'application/pdf', :user)"
    ),
    "chunks": (
        "INSERT INTO chunks (id, tenant_id, document_id, collection_id, version, ordinal, "
        "heading_path, content, token_count, content_hash, embedding) "
        "VALUES (:chunk, :tenant, :document, :collection, 1, 0, 'Leave > Accrual', "
        "'Staff accrue two days of leave per month.', 9, :sha, "
        "CAST(CAST(:embedding AS text) AS vector))"
    ),
}


def chain(tenant: UUID, user: UUID) -> Chain:
    return Chain(tenant, user, new_id(), new_id(), new_id(), new_id())


@dataclass
class Docs:
    a: Chain
    b: Chain


@pytest.fixture
async def docs(sessions: async_sessionmaker[AsyncSession], world: World) -> Docs:
    result = Docs(chain(world.tenant_a, world.alice), chain(world.tenant_b, world.bob))
    for c in (result.a, result.b):
        async with db.tenant_session_for(sessions, c.tenant, c.user) as session:
            for statement in INSERTS.values():
                await session.execute(text(statement), c.params())
    return result


@pytest.mark.parametrize("table", TABLES)
async def test_reads_see_only_the_own_tenant(
    sessions: async_sessionmaker[AsyncSession], docs: Docs, table: str
) -> None:
    async with db.tenant_session_for(sessions, docs.a.tenant, docs.a.user) as session:
        rows = (await session.execute(text(f"SELECT tenant_id FROM {table}"))).all()
        guessed = await session.execute(
            text(f"SELECT 1 FROM {table} WHERE tenant_id = :t"), {"t": docs.b.tenant}
        )
        assert [r.tenant_id for r in rows] == [docs.a.tenant]
        assert guessed.all() == []


@pytest.mark.parametrize("table", TABLES)
async def test_updates_and_deletes_cannot_reach_another_tenant(
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    docs: Docs,
    table: str,
) -> None:
    async with db.tenant_session_for(sessions, docs.a.tenant, docs.a.user) as session:
        updated = await session.execute(
            text(f"UPDATE {table} SET tenant_id = tenant_id WHERE tenant_id = :t"),
            {"t": docs.b.tenant},
        )
        deleted = await session.execute(
            text(f"DELETE FROM {table} WHERE tenant_id = :t"), {"t": docs.b.tenant}
        )
        assert updated.rowcount == 0
        assert deleted.rowcount == 0
    assert await admin.fetchval(f"SELECT count(*) FROM {table}") == 2


@pytest.mark.parametrize("table", TABLES)
async def test_rows_cannot_be_written_into_another_tenant(
    sessions: async_sessionmaker[AsyncSession], docs: Docs, table: str
) -> None:
    # A fresh copy of B's row, written from A's session.
    fresh = chain(docs.b.tenant, docs.b.user)
    params = {
        **docs.b.params(),
        "chunk": fresh.chunk,
        "version_id": fresh.version_id,
        "user": docs.b.user,
    }
    if table == "collections":
        params["collection"] = fresh.collection
    if table == "documents":
        params["document"] = fresh.document
    with pytest.raises(DBAPIError, match="row-level security"):
        async with db.tenant_session_for(sessions, docs.a.tenant, docs.a.user) as session:
            await session.execute(text(INSERTS[table]), params)


@pytest.mark.parametrize("table", TABLES)
async def test_own_rows_cannot_be_moved_to_another_tenant(
    sessions: async_sessionmaker[AsyncSession], docs: Docs, table: str
) -> None:
    with pytest.raises(DBAPIError, match="row-level security"):
        async with db.tenant_session_for(sessions, docs.a.tenant, docs.a.user) as session:
            await session.execute(text(f"UPDATE {table} SET tenant_id = :t"), {"t": docs.b.tenant})


# Rows in A's tenant that point at B's rows. Row-level security does not apply to foreign
# key checks, so only the composite keys (tenant_id, ...) stop these.
CROSS_REFERENCES = {
    "document-in-b-collection": (
        "documents",
        {"document": "fresh", "collection": "b"},
    ),
    "version-of-b-document": (
        "document_versions",
        {"version_id": "fresh", "document": "b", "key": "a-key"},
    ),
    "chunk-of-b-document": (
        "chunks",
        {"chunk": "fresh", "document": "b", "collection": "b"},
    ),
    "grant-on-b-collection": (
        "collection_grants",
        {"collection": "b"},
    ),
    "grant-to-non-member": (
        "collection_grants",
        {"user": "bob"},
    ),
}


@pytest.mark.parametrize(
    ("table", "overrides"), CROSS_REFERENCES.values(), ids=CROSS_REFERENCES.keys()
)
async def test_rows_cannot_reference_another_tenants_rows(
    sessions: async_sessionmaker[AsyncSession],
    docs: Docs,
    world: World,
    table: str,
    overrides: dict[str, str],
) -> None:
    params = docs.a.params()
    for name, source in overrides.items():
        if source == "fresh":
            params[name] = new_id()
        elif source == "b":
            params[name] = getattr(docs.b, name)
        elif source == "bob":
            params[name] = world.bob
        elif source == "a-key":
            params[name] = f"tenants/{docs.a.tenant}/documents/{params['document']}/v1"
    with pytest.raises(IntegrityError, match="foreign key"):
        async with db.tenant_session_for(sessions, docs.a.tenant, docs.a.user) as session:
            await session.execute(text(INSERTS[table]), params)


async def test_a_chunk_must_sit_in_its_documents_collection(
    sessions: async_sessionmaker[AsyncSession], docs: Docs
) -> None:
    other = new_id()
    async with db.tenant_session_for(sessions, docs.a.tenant, docs.a.user) as session:
        await session.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, created_by) "
                "VALUES (:c, :t, 'Other', :u)"
            ),
            {"c": other, "t": docs.a.tenant, "u": docs.a.user},
        )
    with pytest.raises(IntegrityError, match="foreign key"):
        async with db.tenant_session_for(sessions, docs.a.tenant, docs.a.user) as session:
            await session.execute(
                text(INSERTS["chunks"].replace("1, 0,", "1, 1,")),
                {**docs.a.params(), "chunk": new_id(), "collection": other},
            )


async def test_a_version_key_must_sit_under_its_tenants_prefix(
    sessions: async_sessionmaker[AsyncSession], docs: Docs
) -> None:
    params = {
        **docs.a.params(),
        "version_id": new_id(),
        "key": f"tenants/{docs.b.tenant}/documents/{docs.a.document}/v2",
    }
    with pytest.raises(IntegrityError, match="s3_key_in_tenant_prefix"):
        async with db.tenant_session_for(sessions, docs.a.tenant, docs.a.user) as session:
            await session.execute(
                text(INSERTS["document_versions"].replace(", 1,", ", 2,")), params
            )


async def test_embeddings_must_have_the_models_dimension(
    sessions: async_sessionmaker[AsyncSession], docs: Docs
) -> None:
    params = {**docs.a.params(), "chunk": new_id(), "embedding": vector(0.1, 1024)}
    params["sha"] = sha256(b"other").digest()
    with pytest.raises(DBAPIError, match="expected 768 dimensions"):
        async with db.tenant_session_for(sessions, docs.a.tenant, docs.a.user) as session:
            await session.execute(text(INSERTS["chunks"].replace("1, 0,", "1, 1,")), params)


async def test_full_text_column_is_generated_from_heading_and_content(
    sessions: async_sessionmaker[AsyncSession], docs: Docs
) -> None:
    async with db.tenant_session_for(sessions, docs.a.tenant, docs.a.user) as session:
        hits = await session.execute(
            text("SELECT id FROM chunks WHERE tsv @@ plainto_tsquery('simple', 'accrual leave')")
        )
        assert [r.id for r in hits] == [docs.a.chunk]


async def test_deleting_a_document_removes_its_versions_and_chunks(
    sessions: async_sessionmaker[AsyncSession], admin: asyncpg.Connection, docs: Docs
) -> None:
    async with db.tenant_session_for(sessions, docs.a.tenant, docs.a.user) as session:
        await session.execute(text("DELETE FROM documents WHERE id = :d"), {"d": docs.a.document})
    for table in ("document_versions", "chunks"):
        rows = await admin.fetch(f"SELECT tenant_id FROM {table}")
        assert [r["tenant_id"] for r in rows] == [docs.b.tenant], table


async def test_deleting_a_version_removes_only_its_chunks(
    sessions: async_sessionmaker[AsyncSession], admin: asyncpg.Connection, docs: Docs
) -> None:
    async with db.tenant_session_for(sessions, docs.a.tenant, docs.a.user) as session:
        await session.execute(
            text("DELETE FROM document_versions WHERE id = :v"), {"v": docs.a.version_id}
        )
    assert await admin.fetchval("SELECT count(*) FROM documents") == 2
    rows = await admin.fetch("SELECT tenant_id FROM chunks")
    assert [r["tenant_id"] for r in rows] == [docs.b.tenant]


async def test_ending_a_membership_removes_its_grants(
    admin: asyncpg.Connection, docs: Docs
) -> None:
    await admin.execute(
        "DELETE FROM memberships WHERE tenant_id = $1 AND user_id = $2", docs.a.tenant, docs.a.user
    )
    rows = await admin.fetch("SELECT tenant_id FROM collection_grants")
    assert [r["tenant_id"] for r in rows] == [docs.b.tenant]


async def test_collection_access_sees_only_the_session_tenants_grants(
    sessions: async_sessionmaker[AsyncSession], docs: Docs
) -> None:
    """The access function runs as the caller: from another tenant, a grant is invisible."""
    check = text("SELECT collection_access('restricted', :c, :u, false, true)")
    params = {"c": docs.a.collection, "u": docs.a.user}
    async with db.tenant_session_for(sessions, docs.a.tenant, docs.a.user) as session:
        assert (await session.execute(check, params)).scalar_one() is True
    async with db.tenant_session_for(sessions, docs.b.tenant, docs.b.user) as session:
        assert (await session.execute(check, params)).scalar_one() is False
