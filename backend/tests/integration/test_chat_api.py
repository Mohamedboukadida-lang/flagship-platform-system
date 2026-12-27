"""The chat API end to end with fake models: API, Postgres, Redis and the background turn.

Fake chat replies are scripted per test; the embedding fake hashes words and the reranker fake
counts shared words, so retrieval ranks sensibly without a model.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind
from redis.asyncio import Redis

from lotse.core import traces, tracing
from lotse.core.idempotency import request_hash
from lotse.core.ids import new_id
from lotse.core.resources import Resources
from lotse.llm.client import ProviderError
from lotse.llm.embeddings import Embeddings
from lotse.llm.fake import FakeChatClient, FakeEmbeddingClient, FakeReranker
from lotse.llm.gateway import Gateway
from lotse.llm.ledger import SqlLedger
from lotse.llm.tiers import TierConfig
from lotse.main import create_app
from lotse.modules.chat.service import ABSTENTION, stream_key
from lotse.modules.traces.detectors import FailureCode, diagnose

from ..conftest import REDIS_URL, FailingCommits, Jwks, World, make_settings
from ..isolation.test_search import seed

LEAVE = "Full-time staff get two days of leave per month."
QUESTION = "How much leave do I get?"
Streamed = tuple[str | None, str, Any]  # id, event, data


def answer_json(*sentences: tuple[str, list[str]], answerable: bool = True) -> str:
    return json.dumps(
        {
            "answerable": answerable,
            "sentences": [{"text": t, "citations": c} for t, c in sentences],
        }
    )


GOOD = answer_json(("Staff get two days per month.", ["S1"]), ("It accrues monthly.", ["S1"]))


def parse(body: str) -> list[Streamed]:
    events: list[Streamed] = []
    for block in body.split("\n\n"):
        if not block or block.startswith(":"):
            continue
        fields = dict(line.split(": ", 1) for line in block.split("\n"))
        events.append((fields.get("id"), fields["event"], json.loads(fields["data"])))
    return events


class Chat:
    def __init__(self, client: httpx.AsyncClient, jwks: Jwks, models: FakeChatClient) -> None:
        self.client, self.jwks, self.models = client, jwks, models
        self._keys = 0

    def key(self) -> str:
        self._keys += 1
        return f"test-key-{self._keys:04d}"

    async def call(
        self,
        method: str,
        path: str,
        sub: str = "sub-adam",
        tenant: str = "tenant-a",
        headers: dict[str, str] | None = None,
        **kw: Any,
    ) -> httpx.Response:
        auth = {"Authorization": f"Bearer {self.jwks.token(sub)}", "X-Tenant": tenant}
        return await self.client.request(
            method, f"/v1{path}", headers={**auth, **(headers or {})}, **kw
        )

    async def thread(self, title: str = "Leave", sub: str = "sub-adam") -> UUID:
        response = await self.call(
            "POST",
            "/chat/threads",
            sub,
            json={"title": title},
            headers={"Idempotency-Key": self.key()},
        )
        assert response.status_code == 201, response.text
        return UUID(response.json()["id"])

    async def send(
        self,
        thread: UUID,
        content: str = QUESTION,
        key: str | None = None,
        last_event_id: str | None = None,
        sub: str = "sub-adam",
    ) -> httpx.Response:
        headers = {"Idempotency-Key": key or self.key()}
        if last_event_id is not None:
            headers["Last-Event-ID"] = last_event_id
        return await self.call(
            "POST",
            f"/chat/threads/{thread}/messages",
            sub,
            json={"content": content},
            headers=headers,
        )

    async def ask(self, thread: UUID, content: str = QUESTION, **kw: Any) -> list[Streamed]:
        response = await self.send(thread, content, **kw)
        assert response.status_code == 200, response.text
        return parse(response.text)


@pytest.fixture(autouse=True)
async def redis() -> AsyncIterator[Redis]:
    """The test Redis, emptied first: streams and keys of earlier tests stay for a day."""
    client = Redis.from_url(REDIS_URL, socket_timeout=2, socket_connect_timeout=2)
    await client.flushdb()
    yield client
    await client.aclose()


@pytest.fixture
async def chat(app: FastAPI, client: httpx.AsyncClient, jwks: Jwks, world: World) -> Chat:
    """The app with fake models in place of the real endpoints, which tests never reach."""
    resources: Resources = app.state.resources
    models = FakeChatClient()
    resources.gateway = Gateway(
        {"ollama": models},
        TierConfig.from_settings(resources.settings),
        SqlLedger(resources.session_factory),
    )
    resources.embeddings = Embeddings(FakeEmbeddingClient(), model="embed")
    resources.reranker = FakeReranker()
    return Chat(client, jwks, models)


@pytest.fixture
async def handbook(admin: asyncpg.Connection, world: World) -> tuple[UUID, UUID]:
    """Tenant A's handbook, readable by every member: (collection, document)."""
    embed = FakeEmbeddingClient()
    return await seed(
        admin,
        world.tenant_a,
        world.alice,
        [(LEAVE, embed.vector(LEAVE)), ("The canteen opens at noon.", embed.vector("canteen"))],
        title="Leave policy",
    )


async def test_a_turn_streams_the_answer_and_stores_it_with_citations(
    chat: Chat, admin: asyncpg.Connection, world: World, handbook: tuple[UUID, UUID]
) -> None:
    collection, document = handbook
    chat.models.replies = [GOOD]
    thread = await chat.thread()
    response = await chat.send(thread)
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-store"
    events = parse(response.text)
    assert [(e, d) for _, e, d in events[:-2]] == [
        ("status", {"stage": "retrieving"}),
        ("status", {"stage": "generating"}),
        ("token", {"text": "Staff get two days per month."}),
        ("token", {"text": " It accrues monthly."}),
    ]
    ids = [i for i, _, _ in events]
    assert all(i is not None for i in ids)
    assert ids == sorted(ids, key=lambda i: tuple(map(int, str(i).split("-"))))
    _, _, citations = events[-2]
    leave_chunk = await admin.fetchval("SELECT id FROM chunks WHERE content = $1", LEAVE)
    cited = {"chunk_id": str(leave_chunk), "document_id": str(document), "title": "Leave policy"}
    assert citations == [{"sentence": 0, **cited}, {"sentence": 1, **cited}]
    _, done, data = events[-1]
    assert done == "done"
    assert data["abstained"] is None

    stored = await admin.fetch(
        "SELECT id, role, content, meta, trace_id FROM messages ORDER BY id", timeout=5
    )
    assert [(m["role"], m["content"]) for m in stored] == [
        ("user", QUESTION),
        ("assistant", "Staff get two days per month. It accrues monthly."),
    ]
    assert str(stored[1]["id"]) == data["message_id"]
    assert all(m["trace_id"] is not None for m in stored)
    meta = json.loads(stored[1]["meta"])
    assert meta == {
        "intent": "rag",
        "abstained": None,
        "sentences": 2,
        "dropped": 0,
        "repaired": False,
        "hits": 2,
        "sources": 2,
        "rewrite_fallback": "no_history",
        "rerank_fallback": None,
        # Where each sentence ends in `content`, so history can mark citations per sentence.
        "sentence_ends": [29, 49],
    }
    rows = await admin.fetch(
        "SELECT sentence_idx, chunk_id, document_id, collection_id, version FROM citations "
        "ORDER BY sentence_idx"
    )
    assert [tuple(r) for r in rows] == [
        (0, leave_chunk, document, collection, 1),
        (1, leave_chunk, document, collection, 1),
    ]
    # One answer call, no rewrite: the first question has no history. On the ledger.
    assert len(chat.models.calls) == 1
    assert [tuple(r) for r in await admin.fetch("SELECT purpose, user_id FROM llm_calls")] == [
        ("rag.answer", world.adam)
    ]


async def test_history_shows_both_messages_with_readable_citations_only(
    chat: Chat, admin: asyncpg.Connection, handbook: tuple[UUID, UUID]
) -> None:
    collection, document = handbook
    chat.models.replies = [GOOD]
    thread = await chat.thread()
    await chat.ask(thread)
    response = await chat.call("GET", f"/chat/threads/{thread}/messages")
    assert response.status_code == 200
    question, answer = response.json()["items"]
    assert (question["role"], question["content"], question["citations"]) == ("user", QUESTION, [])
    assert question["sentences"] == []
    assert answer["role"] == "assistant"
    assert answer["sentences"] == ["Staff get two days per month.", "It accrues monthly."]
    assert [(c["sentence"], c["document_id"], c["title"]) for c in answer["citations"]] == [
        (0, str(document), "Leave policy"),
        (1, str(document), "Leave policy"),
    ]
    # The collection is restricted afterwards: the citation goes, the text stays.
    await admin.execute(
        "UPDATE collections SET visibility = 'restricted' WHERE id = $1", collection
    )
    answer = (await chat.call("GET", f"/chat/threads/{thread}/messages")).json()["items"][1]
    assert answer["citations"] == []
    assert answer["content"] == "Staff get two days per month. It accrues monthly."
    # An admin may read restricted collections, but not another member's thread.
    other = await chat.call("GET", f"/chat/threads/{thread}/messages", "sub-alice")
    assert other.status_code == 404


async def test_a_follow_up_is_rewritten_with_the_conversation_and_answered_from_it(
    chat: Chat, handbook: tuple[UUID, UUID]
) -> None:
    chat.models.replies = [GOOD, "leave days for part-time staff", GOOD]
    thread = await chat.thread()
    await chat.ask(thread)
    events = await chat.ask(thread, "And for part-time?")
    assert events[-1][1] == "done"
    rewrite, answer = chat.models.calls[1], chat.models.calls[2]
    assert f"user: {QUESTION}" in rewrite.messages[1].content
    assert "assistant: Staff get two days per month." in rewrite.messages[1].content
    assert "And for part-time?" in rewrite.messages[1].content
    assert "<question>\nleave days for part-time staff\n</question>" in answer.messages[1].content


async def test_resuming_with_last_event_id_sends_the_rest_and_makes_no_second_answer(
    chat: Chat, admin: asyncpg.Connection, handbook: tuple[UUID, UUID]
) -> None:
    chat.models.replies = [GOOD]
    thread = await chat.thread()
    key = chat.key()
    first = await chat.ask(thread, key=key)
    resumed = await chat.ask(thread, key=key, last_event_id=str(first[1][0]))
    assert resumed == first[2:]
    # Without Last-Event-ID, the replay is the first response, whole.
    assert await chat.ask(thread, key=key) == first
    assert len(chat.models.calls) == 1
    assert await admin.fetchval("SELECT count(*) FROM messages") == 2


async def test_a_key_reused_with_another_message_conflicts(
    chat: Chat, handbook: tuple[UUID, UUID]
) -> None:
    chat.models.replies = [GOOD]
    thread = await chat.thread()
    key = chat.key()
    await chat.ask(thread, key=key)
    response = await chat.send(thread, "Something else entirely?", key=key)
    assert response.status_code == 409
    assert response.json()["code"] == "conflict"


async def test_a_replayed_thread_key_returns_the_first_thread(
    chat: Chat, admin: asyncpg.Connection
) -> None:
    headers = {"Idempotency-Key": "thread-key-1"}
    first = await chat.call("POST", "/chat/threads", json={"title": "Leave"}, headers=headers)
    again = await chat.call("POST", "/chat/threads", json={"title": "Leave"}, headers=headers)
    other = await chat.call("POST", "/chat/threads", json={"title": "Other"}, headers=headers)
    assert (first.status_code, again.status_code, other.status_code) == (201, 201, 409)
    assert again.json() == first.json()
    assert await admin.fetchval("SELECT count(*) FROM threads") == 1


@pytest.mark.parametrize("path", ["/chat/threads", "/chat/threads/{thread}/messages"])
async def test_a_post_without_an_idempotency_key_is_refused(chat: Chat, path: str) -> None:
    thread = await chat.thread()
    response = await chat.call(
        "POST", path.format(thread=thread), json={"title": "x", "content": "x"}
    )
    assert response.status_code == 422
    assert response.json()["errors"][0]["loc"] == ["header", "Idempotency-Key"]


async def test_another_users_thread_is_not_found_on_every_endpoint(
    chat: Chat, admin: asyncpg.Connection, handbook: tuple[UUID, UUID]
) -> None:
    chat.models.replies = [GOOD]
    thread = await chat.thread()
    answer_id = (await chat.ask(thread))[-1][2]["message_id"]
    for sub, tenant in (("sub-alice", "tenant-a"), ("sub-bob", "tenant-b")):
        checks = [
            await chat.call(
                "POST",
                f"/chat/threads/{thread}/messages",
                sub,
                tenant,
                json={"content": "hi"},
                headers={"Idempotency-Key": chat.key()},
            ),
            await chat.call("GET", f"/chat/threads/{thread}/messages", sub, tenant),
            await chat.call(
                "POST", f"/messages/{answer_id}/feedback", sub, tenant, json={"rating": "down"}
            ),
        ]
        assert [r.status_code for r in checks] == [404, 404, 404], sub
        listed = await chat.call("GET", "/chat/threads", sub, tenant)
        assert listed.json()["items"] == []
    assert await admin.fetchval("SELECT count(*) FROM messages") == 2
    assert await admin.fetchval("SELECT count(*) FROM feedback") == 0


async def test_a_refused_message_releases_its_key(chat: Chat, redis: Redis) -> None:
    missing = await chat.send(new_id())
    assert missing.status_code == 404
    # A retry with the key is a new request, not a replay of the 404.
    assert await redis.keys("idem:*") == []


@pytest.mark.parametrize(
    ("replies", "code"),
    [
        ([ProviderError("answered 400")], "provider_error"),
        (["not json", "still not json"], "model_output_invalid"),
    ],
    ids=["provider", "invalid-twice"],
)
async def test_a_failing_answer_ends_with_an_error_and_stores_no_answer(
    chat: Chat,
    admin: asyncpg.Connection,
    handbook: tuple[UUID, UUID],
    replies: list[str | Exception],
    code: str,
) -> None:
    chat.models.replies = list(replies)
    thread = await chat.thread()
    events = await chat.ask(thread)
    *_, (event_id, event, problem) = events
    assert (event, problem["code"]) == ("error", code)
    assert event_id is not None
    assert set(problem) == {"type", "title", "status", "detail", "code", "trace_id"}
    assert "400" not in problem["detail"]  # the provider's message stays in the logs
    roles = await admin.fetch("SELECT role FROM messages")
    assert [r["role"] for r in roles] == ["user"]


async def test_no_sources_abstains_with_a_fixed_reply_and_no_model_call(
    chat: Chat, admin: asyncpg.Connection
) -> None:
    thread = await chat.thread()
    events = await chat.ask(thread)
    assert [(e, d) for _, e, d in events[2:]] == [
        ("token", {"text": ABSTENTION}),
        ("citations", []),
        ("done", {"message_id": events[-1][2]["message_id"], "abstained": "no_candidates"}),
    ]
    assert chat.models.calls == []
    content, meta = await admin.fetchrow(
        "SELECT content, meta FROM messages WHERE role = 'assistant'"
    )
    assert content == ABSTENTION
    assert json.loads(meta)["abstained"] == "no_candidates"
    assert json.loads(meta)["sentence_ends"] == []
    answer = (await chat.call("GET", f"/chat/threads/{thread}/messages")).json()["items"][1]
    assert (answer["content"], answer["sentences"]) == (ABSTENTION, [])


async def test_a_replay_whose_stream_is_gone_says_so_at_once(
    chat: Chat, app: FastAPI, handbook: tuple[UUID, UUID]
) -> None:
    chat.models.replies = [GOOD]
    thread = await chat.thread()
    key = chat.key()
    first = await chat.ask(thread, key=key)
    question = await app.state.resources.redis.keys("chat:turn:*")
    await app.state.resources.redis.delete(*question)
    [(event_id, event, problem)] = await chat.ask(thread, key=key, last_event_id=first[0][0])
    assert (event_id, event, problem["code"]) == (None, "error", "stream_lost")


async def test_feedback_is_given_once_per_user_and_replaced(
    chat: Chat, admin: asyncpg.Connection, world: World, handbook: tuple[UUID, UUID]
) -> None:
    chat.models.replies = [GOOD]
    thread = await chat.thread()
    answer_id = (await chat.ask(thread))[-1][2]["message_id"]
    path = f"/messages/{answer_id}/feedback"
    first = await chat.call("POST", path, json={"rating": "down", "comment": "Wrong number."})
    second = await chat.call("POST", path, json={"rating": "up"})
    assert (first.status_code, second.status_code) == (204, 204)
    rows = await admin.fetch("SELECT user_id, rating, comment FROM feedback")
    assert [tuple(r) for r in rows] == [(world.adam, "up", "")]
    question = await admin.fetchval("SELECT id FROM messages WHERE role = 'user'")
    on_question = await chat.call("POST", f"/messages/{question}/feedback", json={"rating": "up"})
    bad = await chat.call("POST", path, json={"rating": "meh"})
    assert (on_question.status_code, bad.status_code) == (404, 422)


async def test_threads_are_listed_most_recent_first_in_pages(chat: Chat, world: World) -> None:
    first, second, third = [await chat.thread(t) for t in ("one", "two", "three")]
    await chat.thread("alice's", sub="sub-alice")
    chat.models.replies = []
    await chat.ask(first)  # no sources: abstains, and makes the thread the most recent
    page = (await chat.call("GET", "/chat/threads?limit=2")).json()
    assert [t["id"] for t in page["items"]] == [str(first), str(third)]
    rest = (await chat.call("GET", f"/chat/threads?limit=2&cursor={page['next_cursor']}")).json()
    assert [t["id"] for t in rest["items"]] == [str(second)]
    assert rest["next_cursor"] is None
    bad = await chat.call("GET", "/chat/threads?cursor=not-a-cursor")
    assert (bad.status_code, bad.json()["code"]) == (400, "bad_request")


async def test_the_rewrite_sees_the_last_turns_oldest_first(
    chat: Chat, handbook: tuple[UUID, UUID]
) -> None:
    # rag_history_turns is 4 messages: the fourth question sees the second and third turns.
    chat.models.replies = [GOOD, "q2", GOOD, "q3", GOOD, "q4", GOOD]
    thread = await chat.thread()
    for question in ("first question?", "second question?", "third question?", "fourth?"):
        assert (await chat.ask(thread, question))[-1][1] == "done"
    conversation = chat.models.calls[5].messages[1].content
    assert "first question?" not in conversation
    turns = [line for line in conversation.split("\n") if line.startswith(("user:", "assistant:"))]
    assert [line.split(":")[0] for line in turns] == ["user", "assistant", "user", "assistant"]
    assert (turns[0], turns[2]) == ("user: second question?", "user: third question?")


async def test_a_citation_records_the_version_it_was_answered_from(
    chat: Chat, admin: asyncpg.Connection, handbook: tuple[UUID, UUID]
) -> None:
    _, document = handbook
    await admin.execute(
        "INSERT INTO document_versions "
        "(id, tenant_id, document_id, version, s3_key, sha256, bytes, mime, created_by) "
        "SELECT $1, tenant_id, document_id, 2, s3_key || '-2', sha256, bytes, mime, created_by "
        "FROM document_versions WHERE document_id = $2",
        new_id(),
        document,
    )
    await admin.execute("UPDATE chunks SET version = 2 WHERE document_id = $1", document)
    await admin.execute("UPDATE documents SET current_version = 2 WHERE id = $1", document)
    chat.models.replies = [GOOD]
    await chat.ask(await chat.thread())
    assert {r["version"] for r in await admin.fetch("SELECT version FROM citations")} == {2}


async def test_a_replay_before_the_first_request_stored_its_message_conflicts(
    chat: Chat, app: FastAPI, world: World
) -> None:
    thread = await chat.thread()
    # The first request claimed the key and has not stored its message yet.
    await app.state.resources.idempotency.claim(
        world.tenant_a,
        world.adam,
        f"chat.message:{thread}",
        "in-flight-key",
        request_hash({"content": QUESTION}),
        new_id(),
    )
    response = await chat.send(thread, key="in-flight-key")
    assert (response.status_code, response.json()["code"]) == (409, "conflict")
    assert "in progress" in response.json()["detail"]


async def test_one_key_on_two_threads_is_two_requests(
    chat: Chat, admin: asyncpg.Connection, handbook: tuple[UUID, UUID]
) -> None:
    chat.models.replies = [GOOD, GOOD]
    first, second = await chat.thread(), await chat.thread()
    key = chat.key()
    assert (await chat.ask(first, key=key))[-1][1] == "done"
    assert (await chat.ask(second, key=key))[-1][1] == "done"
    rows = await admin.fetch("SELECT DISTINCT thread_id FROM messages")
    assert {r["thread_id"] for r in rows} == {first, second}


@pytest.fixture
def lenient(lenient_client: httpx.AsyncClient, chat: Chat) -> Chat:
    """`chat` through a client that receives the 500 of an unhandled error."""
    chat.client = lenient_client
    return chat


async def test_a_thread_whose_commit_fails_is_not_reported_and_its_key_is_free(
    lenient: Chat, admin: asyncpg.Connection, failing: FailingCommits
) -> None:
    await failing.on("threads")
    headers = {"Idempotency-Key": "commit-key-1"}
    failed = await lenient.call("POST", "/chat/threads", json={"title": "x"}, headers=headers)
    assert failed.status_code == 500
    await failing.off("threads")
    retried = await lenient.call("POST", "/chat/threads", json={"title": "x"}, headers=headers)
    assert retried.status_code == 201
    assert await admin.fetchval("SELECT count(*) FROM threads") == 1


async def test_feedback_whose_commit_fails_is_not_reported_as_saved(
    lenient: Chat,
    admin: asyncpg.Connection,
    handbook: tuple[UUID, UUID],
    failing: FailingCommits,
) -> None:
    lenient.models.replies = [GOOD]
    answer_id = (await lenient.ask(await lenient.thread()))[-1][2]["message_id"]
    await failing.on("feedback")
    response = await lenient.call("POST", f"/messages/{answer_id}/feedback", json={"rating": "up"})
    assert response.status_code == 500
    assert await admin.fetchval("SELECT count(*) FROM feedback") == 0


# The turn outside a request: time limit and shutdown.


async def stream_of(redis: Redis, message_id: UUID) -> list[tuple[str, dict[str, Any]]]:
    return [
        (f[b"event"].decode(), json.loads(f[b"data"]))
        for _, f in await redis.xrange(stream_key(message_id))
    ]


async def test_a_turn_over_its_time_limit_ends_with_an_error(
    jwks: Jwks, admin: asyncpg.Connection, world: World, handbook: tuple[UUID, UUID]
) -> None:
    app = create_app(make_settings(jwks, chat_turn_seconds=0.3, rag_rerank_seconds=10))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            chat = Chat(client, jwks, FakeChatClient(replies=[GOOD]))
            resources: Resources = app.state.resources
            resources.gateway = Gateway(
                {"ollama": chat.models},
                TierConfig.from_settings(resources.settings),
                SqlLedger(resources.session_factory),
            )
            resources.embeddings = Embeddings(FakeEmbeddingClient(), model="embed")
            resources.reranker = FakeReranker(delay=5)
            events = await chat.ask(await chat.thread())
    assert [e for _, e, _ in events] == ["status", "error"]
    assert events[-1][2]["code"] == "turn_timeout"
    assert chat.models.calls == []


async def test_shutdown_interrupts_a_running_turn_with_an_error(
    jwks: Jwks, admin: asyncpg.Connection, world: World, handbook: tuple[UUID, UUID], redis: Redis
) -> None:
    app = create_app(make_settings(jwks, chat_drain_seconds=0.2, rag_rerank_seconds=30))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            chat = Chat(client, jwks, FakeChatClient(replies=[GOOD]))
            resources: Resources = app.state.resources
            resources.embeddings = Embeddings(FakeEmbeddingClient(), model="embed")
            reranker = FakeReranker(delay=30)
            resources.reranker = reranker
            thread = await chat.thread()
            # The client goes away once the turn is in the reranker; the turn runs on until
            # shutdown cancels it.
            request = asyncio.create_task(chat.send(thread))
            for _ in range(250):
                if reranker.calls:
                    break
                await asyncio.sleep(0.02)
            assert reranker.calls
            request.cancel()
    [name] = await redis.keys("chat:turn:*")
    message_id = UUID(name.decode().rsplit(":", 1)[1])
    events = await stream_of(redis, message_id)
    assert [e for e, _ in events] == ["status", "error"]
    assert events[-1][1]["code"] == "turn_interrupted"


async def test_shutdown_lets_a_turn_that_finishes_in_time_finish(
    jwks: Jwks, admin: asyncpg.Connection, world: World, handbook: tuple[UUID, UUID], redis: Redis
) -> None:
    app = create_app(make_settings(jwks, chat_drain_seconds=10))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            chat = Chat(client, jwks, FakeChatClient(replies=[GOOD]))
            resources: Resources = app.state.resources
            resources.gateway = Gateway(
                {"ollama": chat.models},
                TierConfig.from_settings(resources.settings),
                SqlLedger(resources.session_factory),
            )
            resources.embeddings = Embeddings(FakeEmbeddingClient(), model="embed")
            reranker = FakeReranker(delay=0.5)
            resources.reranker = reranker
            request = asyncio.create_task(chat.send(await chat.thread()))
            for _ in range(250):
                if reranker.calls:
                    break
                await asyncio.sleep(0.02)
            request.cancel()
    [name] = await redis.keys("chat:turn:*")
    events = await stream_of(redis, UUID(name.decode().rsplit(":", 1)[1]))
    assert events[-1][0] == "done"
    assert await admin.fetchval("SELECT count(*) FROM messages WHERE role = 'assistant'") == 1


# Traces


async def finished(exported: InMemorySpanExporter, last: str) -> list[ReadableSpan]:
    """The spans finished so far, once `last` is among them. The turn's span ends just after
    its `done` event is sent, so poll briefly; fails after 5 s."""
    for _ in range(100):
        done = list(exported.get_finished_spans())
        if any(s.name == last for s in done):
            return done
        await asyncio.sleep(0.05)
    raise AssertionError(f"no {last} span")


def parents(done: list[ReadableSpan]) -> dict[str, str | None]:
    """Each span's parent by name, for spans whose names are unique in `done`."""
    names = {s.context.span_id: s.name for s in done}
    unique = [s for s in done if [x.name for x in done].count(s.name) == 1]
    return {s.name: names.get(s.parent.span_id) if s.parent else None for s in unique}


async def test_a_turn_is_one_trace_without_content(
    chat: Chat, world: World, handbook: tuple[UUID, UUID], exported_spans: InMemorySpanExporter
) -> None:
    # Canary words in the question, the answer and the document must reach no span.
    chat.models.replies = [answer_json(("Staff get two days, says Quokkaword.", ["S1"]))]
    thread = await chat.thread()
    exported_spans.clear()
    await chat.ask(thread, "How much leave, Zebraword?")
    done = await finished(exported_spans, "chat.turn")

    assert len({s.context.trace_id for s in done}) == 1
    [request] = [s for s in done if s.kind == SpanKind.SERVER]
    ours = {
        "chat.turn": request.name,
        "rag.rewrite": "chat.turn",
        "rag.retrieve": "chat.turn",
        "llm.embed": "rag.retrieve",
        "rag.rerank": "chat.turn",
        "rag.answer": "chat.turn",
        "llm.complete": "rag.answer",
        "rag.citations": "rag.answer",
    }
    found = parents(done)
    assert {name: found.get(name) for name in ours} == ours
    # Nothing else: the instrumentation's ASGI send and receive spans are left out.
    assert sorted(s.name for s in done) == sorted([request.name, *ours])
    spans_by_name = {s.name: dict(s.attributes or {}) for s in done}
    assert spans_by_name[request.name][tracing.TENANT_ID] == str(world.tenant_a)
    assert spans_by_name["chat.turn"][tracing.OUTCOME] == "answered"
    assert spans_by_name["rag.rewrite"][tracing.RAG_FALLBACK] == "no_history"
    assert spans_by_name["rag.retrieve"][tracing.RAG_HITS] == 2
    assert spans_by_name["rag.rerank"][tracing.RAG_SOURCES] == 2
    assert tracing.RAG_TOP_SCORE in spans_by_name["rag.rerank"]
    assert spans_by_name["rag.citations"] == {
        tracing.TENANT_ID: str(world.tenant_a),  # from its parent: every span has a tenant
        tracing.RAG_SENTENCES: 1,
        tracing.RAG_KEPT: 1,
        tracing.RAG_DROPPED: 0,
    }
    assert spans_by_name["llm.complete"][tracing.PURPOSE] == "rag.answer"
    assert spans_by_name["llm.complete"][tracing.GEN_AI_REQUEST_MODEL] == "qwen2.5:7b"

    everything = " ".join(s.to_json() for s in done)
    for content in ("Zebraword", "Quokkaword", "two days", "How much leave", "per month"):
        assert content not in everything


async def test_a_failed_turn_marks_its_span_and_the_failing_step(
    chat: Chat, handbook: tuple[UUID, UUID], exported_spans: InMemorySpanExporter
) -> None:
    chat.models.replies = ["not json", "still not json"]
    thread = await chat.thread()
    events = await chat.ask(thread)
    assert events[-1][1] == "error"
    done = await finished(exported_spans, "chat.turn")
    codes = {
        s.name: (s.attributes or {}).get(tracing.FAILURE_CODE)
        for s in done
        if s.name in {"chat.turn", "rag.answer"}
    }
    assert codes == {"chat.turn": "model_output_invalid", "rag.answer": "model_output_invalid"}


def diagnosed(done: list[ReadableSpan], *, not_helpful: bool = False) -> list[tuple[str, str]]:
    """The failures the detectors find in a real turn's spans, stored as slice 2 stores them."""
    rows = [row for row in map(traces.to_row, done) if row is not None]
    names = {row.span_id: row.name for row in rows}
    found = diagnose(rows, not_helpful=not_helpful).failures
    return [(failure.code, names[failure.span_id]) for failure in found]


@pytest.mark.parametrize(
    ("replies", "expected"),
    [
        ([ProviderError("answered 400")], [(FailureCode.PROVIDER_ERROR, "llm.complete")]),
        (["not json", "still not json"], [(FailureCode.SCHEMA_VIOLATION, "rag.answer")]),
    ],
    ids=["provider", "invalid-twice"],
)
async def test_the_detectors_find_where_a_real_turn_failed(
    chat: Chat,
    handbook: tuple[UUID, UUID],
    exported_spans: InMemorySpanExporter,
    replies: list[str | Exception],
    expected: list[tuple[FailureCode, str]],
) -> None:
    chat.models.replies = list(replies)
    await chat.ask(await chat.thread())
    assert diagnosed(await finished(exported_spans, "chat.turn")) == expected


async def test_the_detectors_find_a_real_retrieval_miss_and_a_wrong_answer(
    chat: Chat, exported_spans: InMemorySpanExporter
) -> None:
    await chat.ask(await chat.thread())  # no documents: abstains with no candidates
    done = await finished(exported_spans, "chat.turn")
    assert diagnosed(done) == [(FailureCode.RETRIEVAL_MISS, "rag.rerank")]
    assert diagnosed(done, not_helpful=True) == [
        (FailureCode.RETRIEVAL_MISS, "rag.rerank"),
        (FailureCode.WRONG_ANSWER, "chat.turn"),
    ]


UNCITED = answer_json(("Staff get two days per month.", ["S1"]), ("It doubles.", ["S9"]))


@pytest.mark.parametrize(
    ("reply", "expected"),
    [(GOOD, []), (UNCITED, [(FailureCode.UNSUPPORTED_CLAIM, "rag.citations")])],
    ids=["good", "one-sentence-dropped"],
)
async def test_an_answered_real_turn_is_diagnosed_by_its_citations(
    chat: Chat,
    handbook: tuple[UUID, UUID],
    exported_spans: InMemorySpanExporter,
    reply: str,
    expected: list[tuple[FailureCode, str]],
) -> None:
    chat.models.replies = [reply]
    events = await chat.ask(await chat.thread())
    assert (events[-1][1], events[-1][2]["abstained"]) == ("done", None)
    assert diagnosed(await finished(exported_spans, "chat.turn")) == expected
