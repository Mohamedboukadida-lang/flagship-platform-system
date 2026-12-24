"""Search (documents.service.search) as lotse_app: who sees what, and whether it finds it."""

import math
from hashlib import sha256
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core import db
from lotse.core.auth import ROLE_PERMISSIONS, Principal
from lotse.core.ids import new_id
from lotse.modules.documents import service

from ..conftest import World

DIMENSIONS = 768


def unit(axis: int, noise: float = 0.0, seed: int = 0) -> list[float]:
    """A vector along one axis, with a little deterministic noise in the others."""
    values = [noise * math.sin(seed * 7919 + i) for i in range(DIMENSIONS)]
    values[axis] = 1.0
    return values


def literal(values: list[float]) -> str:
    return "[" + ",".join(repr(v) for v in values) + "]"


async def seed(
    admin: asyncpg.Connection,
    tenant: UUID,
    user: UUID,
    chunks: list[tuple[str, list[float]]],
    *,
    visibility: str = "tenant",
    status: str = "ready",
    title: str = "Handbook",
) -> tuple[UUID, UUID]:
    """A collection with one document at version 1 and the given chunks (content, vector)."""
    collection, document = new_id(), new_id()
    await admin.execute(
        "INSERT INTO collections (id, tenant_id, name, visibility, created_by) "
        "VALUES ($1, $2, $3, $4, $5)",
        collection,
        tenant,
        f"c-{collection}",
        visibility,
        user,
    )
    await admin.execute(
        "INSERT INTO documents (id, tenant_id, collection_id, title, status, current_version, "
        "created_by) VALUES ($1, $2, $3, $4, $5, 1, $6)",
        document,
        tenant,
        collection,
        title,
        status,
        user,
    )
    await admin.execute(
        "INSERT INTO document_versions "
        "(id, tenant_id, document_id, version, s3_key, sha256, bytes, mime, created_by) "
        "VALUES ($1, $2, $3, 1, $4, $5, 10, 'text/plain', $6)",
        new_id(),
        tenant,
        document,
        f"tenants/{tenant}/documents/{document}/v1",
        sha256(document.bytes).digest(),
        user,
    )
    await admin.executemany(
        "INSERT INTO chunks (id, tenant_id, document_id, collection_id, version, ordinal, "
        "heading_path, content, token_count, content_hash, embedding) "
        "VALUES ($1, $2, $3, $4, 1, $5, '', $6, 3, $7, $8::text::vector)",
        [
            (
                new_id(),
                tenant,
                document,
                collection,
                i,
                content,
                sha256(content.encode()).digest(),
                literal(vec),
            )
            for i, (content, vec) in enumerate(chunks)
        ],
    )
    return collection, document


def principal(
    world: World, user: UUID, role: str = "member", tenant: UUID | None = None
) -> Principal:
    return Principal(user, tenant or world.tenant_a, role, ROLE_PERMISSIONS[role])


async def search(
    sessions: async_sessionmaker[AsyncSession],
    who: Principal,
    query: str,
    vector: list[float] | None,
    **kwargs: Any,
) -> list[service.SearchHit]:
    async with db.tenant_session_for(sessions, who.tenant_id, who.user_id) as session:
        return await service.search(session, who, query, vector, **kwargs)


async def test_a_restricted_collection_that_crowds_the_index_hides_nothing_readable(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    # 3,000 chunks nearer the question than anything adam may read. Without an iterative
    # scan the index hands back 40 candidates, all restricted, and adam gets nothing.
    await seed(
        admin,
        world.tenant_a,
        world.alice,
        [(f"secret {i}", unit(0, 0.05, i)) for i in range(3000)],
        visibility="restricted",
    )
    await seed(
        admin, world.tenant_a, world.alice, [(f"open {i}", unit(1, 0.05, i)) for i in range(3)]
    )
    await admin.execute("ANALYZE")
    adam = principal(world, world.adam)
    async with db.tenant_session_for(sessions, world.tenant_a, world.adam) as session:
        # pgvector 1.0 scans iteratively by default, 0.8 does not. Start from 0.8's default
        # so this shows that search turns the iterative scan on itself.
        await session.execute(text("SET LOCAL hnsw.iterative_scan = off"))
        hits = await service.search(session, adam, "", unit(0))
    assert sorted(h.content for h in hits) == ["open 0", "open 1", "open 2"]


async def test_grants_and_the_manage_permission_open_a_restricted_collection(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    restricted, _ = await seed(
        admin, world.tenant_a, world.alice, [("secret rule", unit(0))], visibility="restricted"
    )
    await seed(admin, world.tenant_a, world.alice, [("open rule", unit(1))])
    adam, alice = principal(world, world.adam), principal(world, world.alice, "admin")

    assert [h.content for h in await search(sessions, adam, "rule", unit(0))] == ["open rule"]
    assert [h.content for h in await search(sessions, alice, "rule", unit(0))] == [
        "secret rule",
        "open rule",
    ]
    await admin.execute(
        "INSERT INTO collection_grants (tenant_id, collection_id, user_id, can_write) "
        "VALUES ($1, $2, $3, false)",
        world.tenant_a,
        restricted,
        world.adam,
    )
    assert [h.content for h in await search(sessions, adam, "rule", unit(0))] == [
        "secret rule",
        "open rule",
    ]


async def test_another_tenants_chunks_are_never_found(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    await seed(admin, world.tenant_b, world.bob, [("leave policy of tenant b", unit(0))])
    await seed(admin, world.tenant_a, world.alice, [("expenses of tenant a", unit(5))])
    hits = await search(sessions, principal(world, world.alice, "admin"), "leave policy", unit(0))
    assert [h.content for h in hits] == ["expenses of tenant a"]


async def test_only_the_current_version_of_a_ready_document_is_found(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    _, ready = await seed(admin, world.tenant_a, world.alice, [("leave rule v1", unit(0))])
    await seed(
        admin, world.tenant_a, world.alice, [("leave rule pending", unit(0))], status="processing"
    )
    # Version 2 of the ready document is half ingested: its chunks exist, it is not current.
    await admin.execute(
        "INSERT INTO document_versions "
        "(id, tenant_id, document_id, version, s3_key, sha256, bytes, mime, created_by) "
        "SELECT $1, tenant_id, document_id, 2, s3_key || '-2', sha256, bytes, mime, created_by "
        "FROM document_versions WHERE document_id = $2",
        new_id(),
        ready,
    )
    await admin.execute(
        "INSERT INTO chunks (id, tenant_id, document_id, collection_id, version, ordinal, "
        "heading_path, content, token_count, content_hash, embedding) "
        "SELECT $1, tenant_id, document_id, collection_id, 2, 0, '', 'leave rule v2', 3, "
        "content_hash, embedding FROM chunks WHERE document_id = $2",
        new_id(),
        ready,
    )
    hits = await search(sessions, principal(world, world.adam), "leave rule", unit(0))
    assert [h.content for h in hits] == ["leave rule v1"]


async def test_a_hit_names_its_document_collection_and_version(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    # What a citation row records. Version 2 becomes current, so the version is the chunk's.
    collection, document = await seed(admin, world.tenant_a, world.alice, [("rule v1", unit(0))])
    await admin.execute(
        "INSERT INTO document_versions "
        "(id, tenant_id, document_id, version, s3_key, sha256, bytes, mime, created_by) "
        "SELECT $1, tenant_id, document_id, 2, s3_key || '-2', sha256, bytes, mime, created_by "
        "FROM document_versions WHERE document_id = $2",
        new_id(),
        document,
    )
    await admin.execute(
        "INSERT INTO chunks (id, tenant_id, document_id, collection_id, version, ordinal, "
        "heading_path, content, token_count, content_hash, embedding) "
        "SELECT $1, tenant_id, document_id, collection_id, 2, 0, '', 'rule v2', 2, "
        "content_hash, embedding FROM chunks WHERE document_id = $2",
        new_id(),
        document,
    )
    await admin.execute("UPDATE documents SET current_version = 2 WHERE id = $1", document)
    [hit] = await search(sessions, principal(world, world.adam), "rule", unit(0))
    assert (hit.content, hit.document_id, hit.collection_id, hit.version) == (
        "rule v2",
        document,
        collection,
        2,
    )


async def test_words_find_a_chunk_the_vector_misses_and_both_together_rank_first(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    await seed(
        admin,
        world.tenant_a,
        world.alice,
        [
            # Words only: its vector points away from the question, last in vector rank.
            ("parental leave lasts twelve months", [-v for v in unit(0)]),
            ("holiday entitlement", unit(0)),  # vector only
            ("parental leave and holiday entitlement", unit(0, 0.01)),  # both
            ("canteen opening hours", unit(9)),  # neither
        ],
    )
    hits = await search(sessions, principal(world, world.adam), "Parental leave?", unit(0), k=3)
    by_content = {h.content: h for h in hits}
    assert hits[0].content == "parental leave and holiday entitlement"
    assert by_content["parental leave lasts twelve months"].dense_rank is None
    assert by_content["parental leave lasts twelve months"].sparse_rank is not None
    assert "canteen opening hours" not in by_content
    assert hits[0].dense_rank is not None
    assert hits[0].sparse_rank is not None


async def test_search_can_be_limited_to_some_collections(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    handbook, _ = await seed(admin, world.tenant_a, world.alice, [("leave in handbook", unit(0))])
    await seed(admin, world.tenant_a, world.alice, [("leave in wiki", unit(0))])
    hits = await search(
        sessions, principal(world, world.adam), "leave", unit(0), collection_ids=[handbook]
    )
    assert [h.content for h in hits] == ["leave in handbook"]
    assert hits[0].title == "Handbook"


async def test_the_vector_alone_ranks_when_no_word_matches(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    await seed(
        admin,
        world.tenant_a,
        world.alice,
        [("annual leave", unit(0)), ("expenses", unit(1)), ("remote work", unit(2))],
    )
    hits = await search(sessions, principal(world, world.adam), "zzz", unit(2))
    assert [h.content for h in hits][:1] == ["remote work"]
    assert all(h.sparse_rank is None for h in hits)


# Modes (M2 slice 5): words only, the embedding only, or both fused.

MIXED = [
    ("parental leave lasts twelve months", [-v for v in unit(0)]),  # words only
    ("holiday entitlement", unit(0)),  # vector only
    ("parental leave and holiday entitlement", unit(0, 0.01)),  # both
    ("canteen opening hours", unit(9)),  # neither
]


async def test_keyword_mode_ranks_by_words_alone_and_needs_no_vector(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    await seed(admin, world.tenant_a, world.alice, MIXED)
    hits = await search(
        sessions, principal(world, world.adam), "parental leave", None, mode="keyword"
    )
    assert {h.content for h in hits} == {
        "parental leave lasts twelve months",
        "parental leave and holiday entitlement",
    }
    assert all(h.dense_rank is None and h.sparse_rank is not None for h in hits)
    assert [h.score for h in hits] == sorted((h.score for h in hits), reverse=True)


async def test_keyword_mode_without_words_finds_nothing(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    await seed(admin, world.tenant_a, world.alice, MIXED)
    assert await search(sessions, principal(world, world.adam), "?!", None, mode="keyword") == []


async def test_vector_mode_ranks_by_the_embedding_alone(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    await seed(admin, world.tenant_a, world.alice, MIXED)
    hits = await search(
        sessions, principal(world, world.adam), "parental leave", unit(0), mode="vector"
    )
    assert [h.content for h in hits] == [
        "holiday entitlement",
        "parental leave and holiday entitlement",
        "canteen opening hours",
        "parental leave lasts twelve months",
    ]
    assert all(h.sparse_rank is None for h in hits)
    assert [h.dense_rank for h in hits] == [1, 2, 3, 4]


async def test_hybrid_is_the_default_and_uses_both(
    admin: asyncpg.Connection, sessions: async_sessionmaker[AsyncSession], world: World
) -> None:
    await seed(admin, world.tenant_a, world.alice, MIXED)
    adam = principal(world, world.adam)
    default = await search(sessions, adam, "parental leave", unit(0))
    hybrid = await search(sessions, adam, "parental leave", unit(0), mode="hybrid")
    assert default == hybrid
    assert hybrid[0].content == "parental leave and holiday entitlement"
    assert hybrid[0].dense_rank is not None
    assert hybrid[0].sparse_rank is not None


@pytest.mark.parametrize("mode", ["keyword", "vector", "hybrid"])
async def test_every_mode_hides_restricted_collections_and_other_tenants(
    admin: asyncpg.Connection,
    sessions: async_sessionmaker[AsyncSession],
    world: World,
    mode: str,
) -> None:
    await seed(admin, world.tenant_a, world.alice, [("open leave rule", unit(0, 0.02))])
    await seed(
        admin,
        world.tenant_a,
        world.alice,
        [("restricted leave rule", unit(0))],
        visibility="restricted",
    )
    await seed(admin, world.tenant_b, world.bob, [("other tenant leave rule", unit(0))])
    vector = None if mode == "keyword" else unit(0)
    hits = await search(sessions, principal(world, world.adam), "leave rule", vector, mode=mode)
    assert [h.content for h in hits] == ["open leave rule"]
