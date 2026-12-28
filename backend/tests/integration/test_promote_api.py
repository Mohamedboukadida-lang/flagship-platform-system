"""Promoting a failed trace to a candidate test case (M4 slice 5)."""

from uuid import UUID

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core import db, errors
from lotse.core.auth import Principal
from lotse.core.ids import new_id
from lotse.modules.traces import service
from lotse.modules.traces.schemas import PromoteIn

from ..conftest import Jwks, World
from ..isolation.test_search import seed, unit
from .test_traces_api import Store, auth, trace_id

QUESTION = "How many days of leave do staff receive?"
PASSAGE = "Staff receive 28 days of leave."


async def answered(
    admin: asyncpg.Connection, world: World, trace: str, chunks: list[str]
) -> tuple[UUID, list[UUID]]:
    """A question and an answer in `trace` citing one chunk of `chunks` per sentence. Returns
    the question's id and the chunks' ids."""
    _, document = await seed(
        admin, world.tenant_a, world.alice, [(c, unit(n)) for n, c in enumerate(chunks)]
    )
    ids = [
        r["id"]
        for r in await admin.fetch(
            "SELECT id FROM chunks WHERE document_id = $1 ORDER BY ordinal", document
        )
    ]
    thread, question, answer = new_id(), new_id(), new_id()
    await admin.execute(
        "INSERT INTO threads (id, tenant_id, user_id) VALUES ($1, $2, $3)",
        thread,
        world.tenant_a,
        world.adam,
    )
    await admin.executemany(
        "INSERT INTO messages (id, tenant_id, thread_id, role, content, trace_id) "
        "VALUES ($1, $2, $3, $4, $5, $6)",
        [
            (question, world.tenant_a, thread, "user", QUESTION, None),
            (answer, world.tenant_a, thread, "assistant", "28 days.", trace),
        ],
    )
    collection = await admin.fetchval("SELECT collection_id FROM documents WHERE id = $1", document)
    await admin.executemany(
        "INSERT INTO citations (tenant_id, message_id, sentence_idx, chunk_id, document_id, "
        "collection_id, version) VALUES ($1, $2, $3, $4, $5, $6, 1)",
        [
            (world.tenant_a, answer, n, chunk, document, collection)
            for n, chunk in reversed(list(enumerate(ids)))
        ],
    )
    return question, ids


@pytest.fixture
def store(admin: asyncpg.Connection) -> Store:
    return Store(admin)


async def test_a_failed_turn_becomes_one_candidate_with_its_question_and_passages(
    app: FastAPI,
    client: httpx.AsyncClient,
    jwks: Jwks,
    world: World,
    store: Store,
    admin: asyncpg.Connection,
) -> None:
    question, chunks = await answered(admin, world, trace_id(1), [PASSAGE, "Five days carry over."])
    await store.turn(world.tenant_a, trace_id(1), abstained="low_score", question=question)
    url = f"/v1/traces/{trace_id(1)}/promote"
    first = await client.post(url, json={"note": "should have found it"}, headers=auth(jwks))
    assert first.status_code == 201, first.text
    candidate = first.json()
    assert candidate["failure"] == "RETRIEVAL_MISS"
    assert candidate["question"] == QUESTION
    assert candidate["note"] == "should have found it"
    assert [(p["chunk_id"], p["text"]) for p in candidate["passages"]] == [
        (str(chunks[0]), PASSAGE),  # in the order the answer cited them
        (str(chunks[1]), "Five days carry over."),
    ]

    again = await client.post(url, json={"note": "changed my mind"}, headers=auth(jwks))
    assert again.status_code == 200
    assert again.json() == candidate  # unchanged
    rows = await admin.fetch("SELECT tenant_id, created_by FROM eval_candidates")
    assert [(r["tenant_id"], r["created_by"]) for r in rows] == [(world.tenant_a, world.alice)]


async def test_the_failure_can_be_chosen_among_the_traces_own(
    app: FastAPI,
    client: httpx.AsyncClient,
    jwks: Jwks,
    world: World,
    store: Store,
    admin: asyncpg.Connection,
) -> None:
    question, _ = await answered(admin, world, trace_id(1), [PASSAGE])
    await store.turn(world.tenant_a, trace_id(1), abstained="low_score", question=question)
    url = f"/v1/traces/{trace_id(1)}/promote"
    other = await client.post(url, json={"failure": "PROVIDER_ERROR"}, headers=auth(jwks))
    assert other.status_code == 409
    assert other.json()["detail"] == "The trace has no PROVIDER_ERROR failure"
    chosen = await client.post(url, json={"failure": "RETRIEVAL_MISS"}, headers=auth(jwks))
    assert (chosen.status_code, chosen.json()["failure"]) == (201, "RETRIEVAL_MISS")


async def test_a_turn_that_failed_before_answering_has_no_passages(
    app: FastAPI,
    client: httpx.AsyncClient,
    jwks: Jwks,
    world: World,
    store: Store,
    admin: asyncpg.Connection,
) -> None:
    question, _ = await answered(admin, world, trace_id(2), [PASSAGE])  # another trace's answer
    await store.turn(world.tenant_a, trace_id(1), provider_error=True, question=question)
    response = await client.post(f"/v1/traces/{trace_id(1)}/promote", json={}, headers=auth(jwks))
    assert response.status_code == 201
    assert (response.json()["failure"], response.json()["passages"]) == ("PROVIDER_ERROR", [])


async def test_a_passage_re_ingested_away_is_left_out(
    app: FastAPI,
    client: httpx.AsyncClient,
    jwks: Jwks,
    world: World,
    store: Store,
    admin: asyncpg.Connection,
) -> None:
    question, chunks = await answered(admin, world, trace_id(1), [PASSAGE, "Gone soon."])
    await admin.execute("DELETE FROM chunks WHERE id = $1", chunks[1])
    await store.turn(world.tenant_a, trace_id(1), abstained="low_score", question=question)
    response = await client.post(f"/v1/traces/{trace_id(1)}/promote", json={}, headers=auth(jwks))
    assert [p["text"] for p in response.json()["passages"]] == [PASSAGE]


@pytest.mark.parametrize(
    ("kind", "detail"),
    [
        ("healthy", "The trace has no failure"),
        ("no-turn", "Only a chat turn can become a test case"),
        ("question-gone", "The question is no longer stored"),
    ],
)
async def test_a_trace_that_cannot_become_a_case_is_refused(
    app: FastAPI,
    client: httpx.AsyncClient,
    jwks: Jwks,
    world: World,
    store: Store,
    kind: str,
    detail: str,
) -> None:
    if kind == "healthy":
        await store.turn(world.tenant_a, trace_id(1), question=new_id())
    elif kind == "no-turn":
        root = await store.span(world.tenant_a, trace_id(1), "job.run")
        await store.span(
            world.tenant_a, trace_id(1), "llm.complete", parent=root, failure_code="provider_error"
        )
    else:
        await store.turn(world.tenant_a, trace_id(1), provider_error=True, question=new_id())
    response = await client.post(f"/v1/traces/{trace_id(1)}/promote", json={}, headers=auth(jwks))
    assert response.status_code == 409
    assert response.json()["detail"] == detail


async def test_only_an_admin_promotes_and_only_in_its_tenant(
    app: FastAPI,
    client: httpx.AsyncClient,
    jwks: Jwks,
    world: World,
    store: Store,
    admin: asyncpg.Connection,
) -> None:
    await store.turn(world.tenant_b, trace_id(9), provider_error=True, question=new_id())
    url = f"/v1/traces/{trace_id(9)}/promote"
    assert (await client.post(url, json={}, headers=auth(jwks))).status_code == 404
    member = await client.post(url, json={}, headers=auth(jwks, "sub-adam"))
    assert member.status_code == 403
    long_note = await client.post(url, json={"note": "x" * 2001}, headers=auth(jwks))
    assert long_note.status_code == 422
    assert await admin.fetchval("SELECT count(*) FROM eval_candidates") == 0


async def test_reading_traces_is_not_enough_to_promote_one(
    sessions: async_sessionmaker[AsyncSession], world: World, store: Store
) -> None:
    await store.turn(world.tenant_a, trace_id(1), provider_error=True, question=new_id())
    reader = Principal(world.alice, world.tenant_a, "admin", frozenset({"traces:read"}))
    with pytest.raises(errors.Forbidden, match="traces:promote"):
        async with db.tenant_session_for(sessions, world.tenant_a, world.alice) as session:
            await service.promote(session, reader, trace_id(1), PromoteIn(), threshold=None)
