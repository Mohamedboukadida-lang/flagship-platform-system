"""Chat (spec sections 7 and 10, flow A): threads, history with citations, feedback, and turns.

A turn answers one user message. The request stores the message and starts the turn, which
runs as a background task in the API process (ADR 0011) and writes its events to a Redis
stream; the request, and any reconnect, only reads that stream. The answer is stored before
its events are sent, so what a client sees is what history shows.

Threads are private: a thread is found only by the member who started it. Another user's
thread, in this tenant or another, is not found (404), never forbidden.
"""

import asyncio
import base64
import binascii
import json
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from opentelemetry.trace import Span
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core import errors, spans, tracing
from lotse.core.auth import Principal
from lotse.core.db import tenant_session_for
from lotse.core.events import EventStreams
from lotse.core.ids import new_id
from lotse.llm.client import ProviderError
from lotse.llm.embeddings import Embeddings
from lotse.llm.gateway import CallContext, Gateway
from lotse.llm.prompts import Prompts
from lotse.llm.rerank import Reranker
from lotse.modules.chat.schemas import (
    CitationOut,
    FeedbackCreate,
    MessageOut,
    MessagePage,
    ThreadCreate,
    ThreadOut,
    ThreadPage,
)
from lotse.modules.documents import service as documents
from lotse.modules.rag import service as rag
from lotse.settings import Settings

log = logging.getLogger(__name__)

# The stored and streamed reply when the sources hold no answer; the reason is in `meta`,
# so the console can say more, in the user's language.
ABSTENTION = "I could not find an answer to this in your documents."


def sentence_ends(texts: Sequence[str]) -> list[int]:
    """Where each sentence ends in `" ".join(texts)`, the stored answer's content."""
    ends: list[int] = []
    end = -1
    for text_ in texts:
        end += 1 + len(text_)
        ends.append(end)
    return ends


def split_sentences(content: str, ends: Sequence[int] | None) -> list[str]:
    """The sentences of a stored answer, cut at its recorded ends. Empty for a user message,
    an abstention, and an answer stored before ends were recorded."""
    sentences: list[str] = []
    start = 0
    for end in ends or ():
        sentences.append(content[start:end])
        start = end + 1
    return sentences


def stream_key(message_id: UUID) -> str:
    """The Redis stream of the turn that answers this user message."""
    return f"chat:turn:{message_id}"


# Threads.


async def create_thread(
    session: AsyncSession, principal: Principal, thread_id: UUID, body: ThreadCreate
) -> ThreadOut:
    principal.require("chat:use")
    row = (
        await session.execute(
            text(
                "INSERT INTO threads (id, tenant_id, user_id, title) "
                "VALUES (:id, :tenant, :user, :title) RETURNING id, title, created_at, updated_at"
            ),
            {
                "id": thread_id,
                "tenant": principal.tenant_id,
                "user": principal.user_id,
                "title": body.title,
            },
        )
    ).one()
    return ThreadOut.model_validate(row, from_attributes=True)


async def get_thread(session: AsyncSession, principal: Principal, thread_id: UUID) -> ThreadOut:
    principal.require("chat:use")
    row = (
        await session.execute(
            text(
                "SELECT id, title, created_at, updated_at FROM threads "
                "WHERE id = :id AND user_id = :user"
            ),
            {"id": thread_id, "user": principal.user_id},
        )
    ).one_or_none()
    if row is None:
        raise errors.NotFound(f"thread {thread_id} not found for this user")
    return ThreadOut.model_validate(row, from_attributes=True)


def _thread_cursor(thread: ThreadOut) -> str:
    raw = json.dumps([thread.updated_at.isoformat(), str(thread.id)])
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _read_thread_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        at, thread_id = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        moment = datetime.fromisoformat(at)
        if moment.tzinfo is None:
            raise ValueError("cursor time without zone")
        return moment, UUID(thread_id)
    except (ValueError, TypeError, binascii.Error):
        raise errors.BadRequest("malformed cursor", public_detail="Invalid cursor") from None


async def list_threads(
    session: AsyncSession, principal: Principal, *, limit: int, cursor: str | None
) -> ThreadPage:
    """The caller's threads, most recently active first."""
    principal.require("chat:use")
    at, after = _read_thread_cursor(cursor) if cursor is not None else (None, None)
    rows = (
        await session.execute(
            text(
                "SELECT id, title, created_at, updated_at FROM threads WHERE user_id = :user "
                "AND (CAST(:at AS timestamptz) IS NULL "
                "     OR (updated_at, id) < (CAST(:at AS timestamptz), CAST(:after AS uuid))) "
                "ORDER BY updated_at DESC, id DESC LIMIT :limit"
            ),
            {"user": principal.user_id, "at": at, "after": after, "limit": limit + 1},
        )
    ).all()
    items = [ThreadOut.model_validate(r, from_attributes=True) for r in rows[:limit]]
    more = len(rows) > limit
    return ThreadPage(items=items, next_cursor=_thread_cursor(items[-1]) if more else None)


# Messages.


async def start_turn(
    session: AsyncSession,
    events: EventStreams,
    principal: Principal,
    thread_id: UUID,
    message_id: UUID,
    content: str,
    trace_id: str | None,
) -> None:
    """Stores the user's message in their thread and opens the turn's stream.

    The stream's first event is written before the caller commits, so a stored message
    always has a stream: a replay that finds the message also finds its events.
    """
    principal.require("chat:use")
    touched = (
        await session.execute(
            text(
                "UPDATE threads SET updated_at = now() WHERE id = :id AND user_id = :user "
                "RETURNING id"
            ),
            {"id": thread_id, "user": principal.user_id},
        )
    ).one_or_none()
    if touched is None:
        raise errors.NotFound(f"thread {thread_id} not found for this user")
    await session.execute(
        text(
            "INSERT INTO messages (id, tenant_id, thread_id, role, content, trace_id) "
            "VALUES (:id, :tenant, :thread, 'user', :content, :trace)"
        ),
        {
            "id": message_id,
            "tenant": principal.tenant_id,
            "thread": thread_id,
            "content": content,
            "trace": trace_id,
        },
    )
    await events.publish(stream_key(message_id), "status", {"stage": "retrieving"})


async def turn_exists(session: AsyncSession, principal: Principal, message_id: UUID) -> bool:
    """Whether the user message that started a turn is stored. Only for a replay: its key
    belongs to the caller and the thread, so the first request checked both and chose the id."""
    principal.require("chat:use")
    row = (
        await session.execute(text("SELECT 1 FROM messages WHERE id = :id"), {"id": message_id})
    ).one_or_none()
    return row is not None


async def list_messages(
    session: AsyncSession,
    principal: Principal,
    thread_id: UUID,
    *,
    limit: int,
    cursor: UUID | None,
) -> MessagePage:
    """A thread's messages, oldest first, with the citations the caller may still read."""
    await get_thread(session, principal, thread_id)
    rows = (
        await session.execute(
            text(
                "SELECT id, role, content, created_at, "
                "ARRAY(SELECT jsonb_array_elements_text(meta->'sentence_ends'))::int[] AS ends "
                "FROM messages WHERE thread_id = :thread "
                "AND (CAST(:cursor AS uuid) IS NULL OR id > CAST(:cursor AS uuid)) "
                "ORDER BY id LIMIT :limit"
            ),
            {"thread": thread_id, "cursor": cursor, "limit": limit + 1},
        )
    ).all()
    page = rows[:limit]
    cited = (
        await session.execute(
            text(
                "SELECT message_id, sentence_idx, chunk_id, document_id FROM citations "
                "WHERE message_id = ANY(CAST(:ids AS uuid[])) "
                "ORDER BY message_id, sentence_idx, chunk_id"
            ),
            {"ids": [r.id for r in page]},
        )
    ).all()
    titles = await documents.readable_titles(session, principal, [c.document_id for c in cited])
    by_message: dict[UUID, list[CitationOut]] = {}
    for c in cited:
        if c.document_id in titles:
            by_message.setdefault(c.message_id, []).append(
                CitationOut(
                    sentence=c.sentence_idx,
                    chunk_id=c.chunk_id,
                    document_id=c.document_id,
                    title=titles[c.document_id],
                )
            )
    items = [
        MessageOut(
            id=r.id,
            role=r.role,
            content=r.content,
            created_at=r.created_at,
            sentences=split_sentences(r.content, r.ends),
            citations=by_message.get(r.id, []),
        )
        for r in page
    ]
    more = len(rows) > limit
    return MessagePage(items=items, next_cursor=str(items[-1].id) if more else None)


async def give_feedback(
    session: AsyncSession, principal: Principal, message_id: UUID, body: FeedbackCreate
) -> None:
    """Up or down on an answer in the caller's own thread; giving it again replaces it."""
    principal.require("chat:use")
    row = (
        await session.execute(
            text(
                "INSERT INTO feedback (tenant_id, message_id, user_id, rating, comment) "
                "SELECT m.tenant_id, m.id, :user, :rating, :comment "
                "FROM messages m JOIN threads t ON t.id = m.thread_id "
                "WHERE m.id = :id AND m.role = 'assistant' AND t.user_id = :user "
                "ON CONFLICT (message_id, user_id) DO UPDATE "
                "SET rating = EXCLUDED.rating, comment = EXCLUDED.comment, updated_at = now() "
                "RETURNING message_id"
            ),
            {
                "id": message_id,
                "user": principal.user_id,
                "rating": body.rating,
                "comment": body.comment,
            },
        )
    ).one_or_none()
    if row is None:
        raise errors.NotFound(f"answer {message_id} not found for this user")


async def traces_rated_down(
    session: AsyncSession, principal: Principal, trace_ids: Sequence[str]
) -> set[str]:
    """The traces among `trace_ids` whose answer someone in the tenant rated "Not helpful".
    For the forensics viewer (M4): it reads every member's ratings, hence its permission."""
    principal.require("traces:read")
    if not trace_ids:
        return set()
    rows = await session.execute(
        text(
            "SELECT DISTINCT m.trace_id FROM feedback f "
            "JOIN messages m ON m.tenant_id = f.tenant_id AND m.id = f.message_id "
            "WHERE f.rating = 'down' AND m.trace_id = ANY(CAST(:ids AS text[]))"
        ),
        {"ids": list(trace_ids)},
    )
    return {r.trace_id for r in rows}


@dataclass(frozen=True, slots=True)
class CitedPassage:
    document_id: UUID
    chunk_id: UUID
    text: str


@dataclass(frozen=True, slots=True)
class TurnCase:
    question: str
    passages: tuple[CitedPassage, ...]  # in citation order, each chunk once


async def turn_case(
    session: AsyncSession, principal: Principal, trace_id: str, question_id: UUID
) -> TurnCase:
    """A turn's question and the passages its answer cited, for a candidate test case (M4).
    Any member's turn, hence its permission. A failed turn stored no answer, so it has no
    passages; a passage whose chunk was re-ingested away is left out."""
    principal.require("traces:promote")
    question = (
        await session.execute(
            text("SELECT content FROM messages WHERE id = :id AND role = 'user'"),
            {"id": question_id},
        )
    ).scalar_one_or_none()
    if question is None:
        raise errors.NotFound(f"question {question_id} not found")
    cited = (
        await session.execute(
            text(
                "SELECT c.document_id, c.chunk_id, min(c.sentence_idx) AS first FROM citations c "
                "JOIN messages m ON m.tenant_id = c.tenant_id AND m.id = c.message_id "
                "WHERE m.trace_id = :trace AND m.role = 'assistant' "
                "GROUP BY c.document_id, c.chunk_id ORDER BY first, c.chunk_id"
            ),
            {"trace": trace_id},
        )
    ).all()
    passages = []
    for c in cited:
        try:
            passage = await documents.get_passage(session, principal, c.document_id, c.chunk_id)
        except errors.NotFound:
            continue
        passages.append(CitedPassage(c.document_id, c.chunk_id, passage.content))
    return TurnCase(question, tuple(passages))


# The turn.


class TurnTimeout(errors.AppError):
    status, code, title = 504, "turn_timeout", "Answer took too long"


class TurnInterrupted(errors.AppError):
    status, code, title = 503, "turn_interrupted", "Answer interrupted"


@dataclass(frozen=True)
class TurnConfig:
    history_turns: int
    rewrite_seconds: float
    rerank_keep: int
    rerank_candidates: int
    rerank_seconds: float
    abstain_threshold: float | None
    turn_seconds: float

    @classmethod
    def from_settings(cls, settings: Settings) -> "TurnConfig":
        return cls(
            history_turns=settings.rag_history_turns,
            rewrite_seconds=settings.rag_rewrite_seconds,
            rerank_keep=settings.rag_rerank_keep,
            rerank_candidates=settings.rag_rerank_candidates,
            rerank_seconds=settings.rag_rerank_seconds,
            abstain_threshold=settings.rag_abstain_threshold,
            turn_seconds=settings.chat_turn_seconds,
        )


@dataclass(frozen=True)
class TurnDeps:
    sessions: async_sessionmaker[AsyncSession]
    events: EventStreams
    gateway: Gateway
    prompts: Prompts
    embeddings: Embeddings
    reranker: Reranker | None
    config: TurnConfig


@dataclass(frozen=True)
class _Answered:
    message_id: UUID
    answer: rag.Answer


async def _history(
    session: AsyncSession, thread_id: UUID, before: UUID, turns: int
) -> list[rag.Turn]:
    """The last `turns` messages before the given one, oldest first."""
    rows = (
        await session.execute(
            text(
                "SELECT role, content FROM messages WHERE thread_id = :thread AND id < :before "
                "ORDER BY id DESC LIMIT :turns"
            ),
            {"thread": thread_id, "before": before, "turns": turns},
        )
    ).all()
    return [rag.Turn(r.role, r.content) for r in reversed(rows)]


async def _answer(
    deps: TurnDeps,
    principal: Principal,
    thread_id: UUID,
    question_id: UUID,
    question: str,
    trace_id: str | None,
) -> _Answered:
    config = deps.config
    ctx = CallContext(tenant_id=principal.tenant_id, user_id=principal.user_id)
    async with tenant_session_for(deps.sessions, principal.tenant_id, principal.user_id) as s:
        history = await _history(s, thread_id, question_id, config.history_turns)
    rewritten = await rag.rewrite(
        deps.gateway,
        deps.prompts,
        ctx,
        question,
        history,
        turns=config.history_turns,
        budget_seconds=config.rewrite_seconds,
    )
    async with tenant_session_for(deps.sessions, principal.tenant_id, principal.user_id) as s:
        hits = await rag.retrieve(s, principal, deps.embeddings, rewritten.query)
    reranked = await rag.rerank(
        deps.reranker,
        rewritten.query,
        hits,
        keep=config.rerank_keep,
        candidates=config.rerank_candidates,
        budget_seconds=config.rerank_seconds,
    )
    await deps.events.publish(stream_key(question_id), "status", {"stage": "generating"})
    # The standalone query, not the raw question: a follow-up such as "and for part-time
    # staff?" means nothing to the answer model without the conversation.
    result = await rag.answer(
        deps.gateway,
        deps.prompts,
        ctx,
        rewritten.query,
        reranked,
        threshold=config.abstain_threshold,
    )
    answer_id = new_id()
    meta = {
        "intent": "rag",
        "abstained": result.abstained,
        "sentences": len(result.sentences),
        "dropped": result.dropped,
        "repaired": result.repaired,
        "hits": len(hits),
        "sources": len(reranked.hits),
        "rewrite_fallback": rewritten.fallback,
        "rerank_fallback": reranked.fallback,
        "sentence_ends": (
            []
            if result.abstained is not None
            else sentence_ends([s.text for s in result.sentences])
        ),
    }
    async with tenant_session_for(deps.sessions, principal.tenant_id, principal.user_id) as s:
        await s.execute(
            text(
                "INSERT INTO messages (id, tenant_id, thread_id, role, content, meta, trace_id) "
                "VALUES (:id, :tenant, :thread, 'assistant', :content, CAST(:meta AS jsonb), "
                ":trace)"
            ),
            {
                "id": answer_id,
                "tenant": principal.tenant_id,
                "thread": thread_id,
                "content": _content(result),
                "meta": json.dumps(meta),
                "trace": trace_id,
            },
        )
        rows = [
            {
                "tenant": principal.tenant_id,
                "message": answer_id,
                "sentence": i,
                "chunk": hit.chunk_id,
                "document": hit.document_id,
                "collection": hit.collection_id,
                "version": hit.version,
            }
            for i, sentence in enumerate(result.sentences)
            for hit in sentence.sources
        ]
        if rows:
            await s.execute(
                text(
                    "INSERT INTO citations (tenant_id, message_id, sentence_idx, chunk_id, "
                    "document_id, collection_id, version) "
                    "VALUES (:tenant, :message, :sentence, :chunk, :document, :collection, "
                    ":version)"
                ),
                rows,
            )
    return _Answered(answer_id, result)


def _content(result: rag.Answer) -> str:
    if result.abstained is not None:
        return ABSTENTION
    return " ".join(sentence.text for sentence in result.sentences)


async def _send_answer(events: EventStreams, key: str, answered: _Answered) -> None:
    result = answered.answer
    if result.abstained is not None:
        await events.publish(key, "token", {"text": ABSTENTION})
    for i, sentence in enumerate(result.sentences):
        await events.publish(key, "token", {"text": (" " if i else "") + sentence.text})
    await events.publish(
        key,
        "citations",
        [
            {
                "sentence": i,
                "chunk_id": str(hit.chunk_id),
                "document_id": str(hit.document_id),
                "title": hit.title,
            }
            for i, sentence in enumerate(result.sentences)
            for hit in sentence.sources
        ],
    )
    await events.publish(
        key, "done", {"message_id": str(answered.message_id), "abstained": result.abstained}
    )


async def run_turn(
    deps: TurnDeps,
    principal: Principal,
    thread_id: UUID,
    question_id: UUID,
    question: str,
    trace_id: str | None,
) -> None:
    """Answers the question and sends the answer, or an `error` event, on the turn's stream.

    Never raises, except when cancelled: a failure is the stream's last event, and no answer
    is stored for it. Cancellation (shutdown) sends `error` too, then propagates. One
    `chat.turn` span covers it, in the trace of the request that started it.
    """
    attributes = {
        tracing.TENANT_ID: str(principal.tenant_id),
        tracing.THREAD_ID: str(thread_id),
        tracing.MESSAGE_ID: str(question_id),
    }
    with spans.span("chat.turn", attributes) as turn_span:
        await _run_turn(deps, principal, thread_id, question_id, question, trace_id, turn_span)


async def _run_turn(
    deps: TurnDeps,
    principal: Principal,
    thread_id: UUID,
    question_id: UUID,
    question: str,
    trace_id: str | None,
    turn_span: Span,
) -> None:
    key = stream_key(question_id)
    started = time.monotonic()
    fields: dict[str, Any] = {
        "tenant_id": str(principal.tenant_id),
        "thread_id": str(thread_id),
        "message_id": str(question_id),
    }
    problem: dict[str, Any] | None = None
    try:
        async with asyncio.timeout(deps.config.turn_seconds):
            answered = await _answer(deps, principal, thread_id, question_id, question, trace_id)
    except asyncio.CancelledError:
        spans.fail(turn_span, TurnInterrupted.code)
        await _send_error(deps.events, key, errors.problem_of(TurnInterrupted()), fields)
        raise
    except TimeoutError:
        problem = errors.problem_of(TurnTimeout())
    except errors.AppError as exc:
        problem = errors.problem_of(exc)
    except ProviderError as exc:
        log.warning("chat turn provider error", extra={**fields, "error": type(exc).__name__})
        problem = errors.problem_of(errors.ProviderError())
    except Exception:
        log.exception("chat turn failed", extra=fields)
        problem = errors.problem_of(errors.AppError())
    duration_ms = round((time.monotonic() - started) * 1000)
    if problem is not None:
        spans.fail(turn_span, problem["code"])
        turn_span.set_attribute(tracing.OUTCOME, problem["code"])
        log.warning(
            "chat turn",
            extra={**fields, "outcome": problem["code"], "duration_ms": duration_ms},
        )
        await _send_error(deps.events, key, problem, fields)
        return
    outcome = "answered" if answered.answer.abstained is None else "abstained"
    turn_span.set_attribute(tracing.OUTCOME, outcome)
    log.info(
        "chat turn",
        extra={
            **fields,
            "outcome": outcome,
            "answer_id": str(answered.message_id),
            "duration_ms": duration_ms,
        },
    )
    try:
        await _send_answer(deps.events, key, answered)
    except Exception:
        # The answer is stored; a reader reports the stream as lost and history has it.
        log.exception("chat turn events not sent", extra=fields)


async def _send_error(
    events: EventStreams, key: str, problem: dict[str, Any], fields: dict[str, Any]
) -> None:
    try:
        await events.publish(key, "error", problem)
    except Exception:
        # Redis is down: a reader, if any, reports the stream as lost when it goes quiet.
        log.exception("chat turn error not sent", extra=fields)
