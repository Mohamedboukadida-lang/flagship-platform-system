"""Isolation of the chat tables (migrations 0006 and 0007), as the runtime role lotse_app.

Each tenant gets the same chain: a collection and document to cite, a thread, a user message,
an assistant message with a citation and the user's feedback on it, and a ledger row. Every
row is written through a tenant session, so the setup itself proves the app role can write
its own tenant's rows.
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

TABLES = ["threads", "messages", "citations", "feedback", "llm_calls"]
APPEND_ONLY = ["messages", "citations", "llm_calls"]
DIMENSIONS = 768


@dataclass
class Chain:
    tenant: UUID
    user: UUID
    collection: UUID
    document: UUID
    chunk: UUID
    thread: UUID
    question: UUID
    answer: UUID
    call: UUID

    def params(self) -> dict[str, Any]:
        return {
            "tenant": self.tenant,
            "user": self.user,
            "collection": self.collection,
            "document": self.document,
            "chunk": self.chunk,
            "thread": self.thread,
            "question": self.question,
            "answer": self.answer,
            "call": self.call,
            "key": f"tenants/{self.tenant}/documents/{self.document}/v1",
            "sha": sha256(str(self.document).encode()).digest(),
            "embedding": "[" + ",".join(["0.1"] * DIMENSIONS) + "]",
        }


# Something to cite: a collection with one ready document and one chunk.
SOURCE = [
    "INSERT INTO collections (id, tenant_id, name, created_by) "
    "VALUES (:collection, :tenant, 'Handbook', :user)",
    "INSERT INTO documents (id, tenant_id, collection_id, title, status, current_version, "
    "created_by) VALUES (:document, :tenant, :collection, 'Leave policy', 'ready', 1, :user)",
    "INSERT INTO document_versions "
    "(id, tenant_id, document_id, version, s3_key, sha256, bytes, mime, created_by) "
    "VALUES (gen_random_uuid(), :tenant, :document, 1, :key, :sha, 1024, 'text/plain', :user)",
    "INSERT INTO chunks (id, tenant_id, document_id, collection_id, version, ordinal, "
    "content, token_count, content_hash, embedding) "
    "VALUES (:chunk, :tenant, :document, :collection, 1, 0, 'Two days of leave per month.', "
    "7, :sha, CAST(CAST(:embedding AS text) AS vector))",
]

# One row per chat table, in dependency order, from a chain's parameters.
INSERTS = {
    "threads": (
        "INSERT INTO threads (id, tenant_id, user_id, title) "
        "VALUES (:thread, :tenant, :user, 'Leave')"
    ),
    "messages": (
        "INSERT INTO messages (id, tenant_id, thread_id, role, content) "
        "VALUES (:question, :tenant, :thread, 'user', 'How much leave do I get?')"
    ),
    "answer": (
        "INSERT INTO messages (id, tenant_id, thread_id, role, content, meta) "
        "VALUES (:answer, :tenant, :thread, 'assistant', 'Two days per month.', "
        '\'{"intent": "rag"}\')'
    ),
    "citations": (
        "INSERT INTO citations "
        "(tenant_id, message_id, sentence_idx, chunk_id, document_id, collection_id, version) "
        "VALUES (:tenant, :answer, 0, :chunk, :document, :collection, 1)"
    ),
    "feedback": (
        "INSERT INTO feedback (tenant_id, message_id, user_id, rating, comment) "
        "VALUES (:tenant, :answer, :user, 'down', 'Wrong number.')"
    ),
    "llm_calls": (
        "INSERT INTO llm_calls (id, tenant_id, user_id, purpose, tier, model, input_tokens, "
        "output_tokens, cost_usd, latency_ms) "
        "VALUES (:call, :tenant, :user, 'rag.answer', 'strong', 'model-x', 900, 120, "
        "0.0021, 850)"
    ),
}


def chain(tenant: UUID, user: UUID) -> Chain:
    return Chain(tenant, user, *(new_id() for _ in range(7)))


@dataclass
class Chats:
    a: Chain
    b: Chain


@pytest.fixture
async def chats(sessions: async_sessionmaker[AsyncSession], world: World) -> Chats:
    result = Chats(chain(world.tenant_a, world.alice), chain(world.tenant_b, world.bob))
    for c in (result.a, result.b):
        async with db.tenant_session_for(sessions, c.tenant, c.user) as session:
            for statement in [*SOURCE, *INSERTS.values()]:
                await session.execute(text(statement), c.params())
    return result


async def count(admin: asyncpg.Connection, table: str) -> int:
    value = await admin.fetchval(f"SELECT count(*) FROM {table}")
    assert isinstance(value, int)
    return value


@pytest.mark.parametrize("table", TABLES)
async def test_reads_see_only_the_own_tenant(
    sessions: async_sessionmaker[AsyncSession], chats: Chats, table: str
) -> None:
    async with db.tenant_session_for(sessions, chats.a.tenant, chats.a.user) as session:
        rows = (await session.execute(text(f"SELECT DISTINCT tenant_id FROM {table}"))).all()
        guessed = await session.execute(
            text(f"SELECT 1 FROM {table} WHERE tenant_id = :t"), {"t": chats.b.tenant}
        )
        assert [r.tenant_id for r in rows] == [chats.a.tenant]
        assert guessed.all() == []


@pytest.mark.parametrize("table", TABLES)
async def test_rows_cannot_be_written_into_another_tenant(
    sessions: async_sessionmaker[AsyncSession], chats: Chats, table: str
) -> None:
    # B's own chain with fresh ids, written from A's session.
    params = {**chats.b.params(), "thread": new_id(), "question": new_id(), "call": new_id()}
    if table == "citations":
        params["chunk"] = new_id()
    with pytest.raises(DBAPIError, match="row-level security"):
        async with db.tenant_session_for(sessions, chats.a.tenant, chats.a.user) as session:
            await session.execute(text(INSERTS[table]), params)


async def test_threads_cannot_be_changed_or_moved_across_tenants(
    sessions: async_sessionmaker[AsyncSession], admin: asyncpg.Connection, chats: Chats
) -> None:
    async with db.tenant_session_for(sessions, chats.a.tenant, chats.a.user) as session:
        updated = await session.execute(
            text("UPDATE threads SET title = 'mine' WHERE tenant_id = :t"), {"t": chats.b.tenant}
        )
        deleted = await session.execute(
            text("DELETE FROM threads WHERE tenant_id = :t"), {"t": chats.b.tenant}
        )
        assert updated.rowcount == 0
        assert deleted.rowcount == 0
    assert await count(admin, "threads") == 2
    with pytest.raises(DBAPIError, match="row-level security"):
        async with db.tenant_session_for(sessions, chats.a.tenant, chats.a.user) as session:
            await session.execute(text("UPDATE threads SET tenant_id = :t"), {"t": chats.b.tenant})


@pytest.mark.parametrize("table", APPEND_ONLY)
@pytest.mark.parametrize("statement", ["UPDATE {} SET tenant_id = tenant_id", "DELETE FROM {}"])
async def test_history_and_ledger_are_append_only(
    sessions: async_sessionmaker[AsyncSession], chats: Chats, table: str, statement: str
) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        async with db.tenant_session_for(sessions, chats.a.tenant, chats.a.user) as session:
            await session.execute(text(statement.format(table)))


async def test_feedback_can_be_replaced_but_not_deleted_and_not_across_tenants(
    sessions: async_sessionmaker[AsyncSession], admin: asyncpg.Connection, chats: Chats
) -> None:
    async with db.tenant_session_for(sessions, chats.a.tenant, chats.a.user) as session:
        mine = await session.execute(
            text("UPDATE feedback SET rating = 'up', comment = '' WHERE message_id = :m"),
            {"m": chats.a.answer},
        )
        theirs = await session.execute(
            text("UPDATE feedback SET rating = 'up' WHERE message_id = :m"), {"m": chats.b.answer}
        )
        assert mine.rowcount == 1
        assert theirs.rowcount == 0
    assert (
        await admin.fetchval("SELECT rating FROM feedback WHERE message_id = $1", chats.b.answer)
        == "down"
    )
    with pytest.raises(DBAPIError, match="permission denied"):
        async with db.tenant_session_for(sessions, chats.a.tenant, chats.a.user) as session:
            await session.execute(text("DELETE FROM feedback"))


@pytest.mark.parametrize(
    ("change", "complaint"),
    [({"rating": "meh"}, "check"), ({"comment": "x" * 2001}, "check")],
    ids=["rating", "long-comment"],
)
async def test_feedback_refuses_malformed_rows(
    sessions: async_sessionmaker[AsyncSession], chats: Chats, change: dict[str, Any], complaint: str
) -> None:
    row = {"rating": "up", "comment": "", **change}
    with pytest.raises(IntegrityError, match=complaint):
        async with db.tenant_session_for(sessions, chats.a.tenant, chats.a.user) as session:
            await session.execute(
                text(
                    "UPDATE feedback SET rating = :rating, comment = :comment WHERE message_id = :m"
                ),
                {**row, "m": chats.a.answer},
            )


# Rows in A's tenant that point at B's rows. Row-level security does not apply to foreign
# key checks, so only the composite keys (tenant_id, ...) stop these.
CROSS_REFERENCES = {
    "thread-of-b-user": ("threads", {"thread": "fresh", "user": "bob"}),
    "message-in-b-thread": ("messages", {"question": "fresh", "thread": "b"}),
    "citation-on-b-message": ("citations", {"answer": "b"}),
    "citation-of-b-document": (
        "citations",
        {"chunk": "fresh", "document": "b", "collection": "b"},
    ),
    "feedback-on-b-message": ("feedback", {"answer": "b"}),
    "feedback-by-b-user": ("feedback", {"answer": "fresh-answer", "user": "bob"}),
}


@pytest.mark.parametrize(
    ("table", "overrides"), CROSS_REFERENCES.values(), ids=CROSS_REFERENCES.keys()
)
async def test_rows_cannot_reference_another_tenants_rows(
    sessions: async_sessionmaker[AsyncSession],
    chats: Chats,
    world: World,
    table: str,
    overrides: dict[str, str],
) -> None:
    params = chats.a.params()
    for name, source in overrides.items():
        if source == "fresh":
            params[name] = new_id()
        elif source == "b":
            params[name] = getattr(chats.b, name)
        elif source == "bob":
            params[name] = world.bob
        elif source == "fresh-answer":  # A's own new answer, so only the user is foreign
            params[name] = new_id()
            async with db.tenant_session_for(sessions, chats.a.tenant, chats.a.user) as session:
                await session.execute(text(INSERTS["answer"]), {**params, "answer": params[name]})
    with pytest.raises(IntegrityError, match="foreign key"):
        async with db.tenant_session_for(sessions, chats.a.tenant, chats.a.user) as session:
            await session.execute(text(INSERTS[table]), params)


async def test_a_citation_must_name_its_documents_collection(
    sessions: async_sessionmaker[AsyncSession], chats: Chats
) -> None:
    other = new_id()
    async with db.tenant_session_for(sessions, chats.a.tenant, chats.a.user) as session:
        await session.execute(
            text(
                "INSERT INTO collections (id, tenant_id, name, created_by) "
                "VALUES (:c, :t, 'Other', :u)"
            ),
            {"c": other, "t": chats.a.tenant, "u": chats.a.user},
        )
    with pytest.raises(IntegrityError, match="foreign key"):
        async with db.tenant_session_for(sessions, chats.a.tenant, chats.a.user) as session:
            await session.execute(
                text(INSERTS["citations"]),
                {**chats.a.params(), "chunk": new_id(), "collection": other},
            )


async def test_deleting_a_thread_removes_its_messages_and_citations(
    sessions: async_sessionmaker[AsyncSession], admin: asyncpg.Connection, chats: Chats
) -> None:
    async with db.tenant_session_for(sessions, chats.a.tenant, chats.a.user) as session:
        await session.execute(text("DELETE FROM threads WHERE id = :id"), {"id": chats.a.thread})
    assert await count(admin, "messages") == 2
    assert await count(admin, "citations") == 1
    assert await count(admin, "feedback") == 1
    assert await count(admin, "llm_calls") == 2  # spend stays on the books


async def test_reingesting_a_document_keeps_the_citation(
    sessions: async_sessionmaker[AsyncSession], admin: asyncpg.Connection, chats: Chats
) -> None:
    # finish_ingest deletes the chunks of replaced versions; history must not depend on them.
    async with db.tenant_session_for(sessions, chats.a.tenant, chats.a.user) as session:
        await session.execute(text("DELETE FROM chunks WHERE id = :id"), {"id": chats.a.chunk})
    assert await count(admin, "citations") == 2


async def test_deleting_a_document_removes_its_citations(
    sessions: async_sessionmaker[AsyncSession], admin: asyncpg.Connection, chats: Chats
) -> None:
    async with db.tenant_session_for(sessions, chats.a.tenant, chats.a.user) as session:
        await session.execute(
            text("DELETE FROM documents WHERE id = :id"), {"id": chats.a.document}
        )
    assert (
        await admin.fetchval("SELECT count(*) FROM citations WHERE tenant_id = $1", chats.a.tenant)
        == 0
    )
    assert await count(admin, "messages") == 4  # the answer text stays


async def test_ending_a_membership_removes_the_members_threads(
    admin: asyncpg.Connection, chats: Chats
) -> None:
    await admin.execute(
        "DELETE FROM memberships WHERE tenant_id = $1 AND user_id = $2",
        chats.a.tenant,
        chats.a.user,
    )
    assert (
        await admin.fetchval("SELECT count(*) FROM threads WHERE tenant_id = $1", chats.a.tenant)
        == 0
    )
    assert (
        await admin.fetchval("SELECT count(*) FROM messages WHERE tenant_id = $1", chats.a.tenant)
        == 0
    )
    assert (
        await admin.fetchval("SELECT count(*) FROM feedback WHERE tenant_id = $1", chats.a.tenant)
        == 0
    )
    assert await count(admin, "llm_calls") == 2


@pytest.mark.parametrize(
    ("change", "complaint"),
    [
        ({"tier": "cache"}, "check"),  # a cache hit must say which cache
        ({"purpose": "RAG answer"}, "check"),
        ({"prompt_hash": "not-a-hash"}, "check"),
        ({"cost_usd": -1}, "check"),
    ],
    ids=["cache-tier", "purpose", "prompt-hash", "negative-cost"],
)
async def test_the_ledger_refuses_malformed_rows(
    sessions: async_sessionmaker[AsyncSession], chats: Chats, change: dict[str, Any], complaint: str
) -> None:
    columns = {
        "id": new_id(),
        "tenant_id": chats.a.tenant,
        "purpose": "rag.answer",
        "tier": "strong",
        "model": "model-x",
        "input_tokens": 1,
        "output_tokens": 1,
        "cost_usd": 0,
        "latency_ms": 1,
        **change,
    }
    names = ", ".join(columns)
    values = ", ".join(f":{name}" for name in columns)
    with pytest.raises(IntegrityError, match=complaint):
        async with db.tenant_session_for(sessions, chats.a.tenant, chats.a.user) as session:
            await session.execute(
                text(f"INSERT INTO llm_calls ({names}) VALUES ({values})"), columns
            )
