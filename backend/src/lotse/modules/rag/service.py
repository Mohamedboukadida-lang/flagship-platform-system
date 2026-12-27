"""Document questions (spec section 10): query rewrite, search, rerank, the abstention check,
and the answer with validated citations.

The search itself is `documents.service.search`, which owns the tables it reads; this module
decides what to search for, how, which hits are good enough, and what may be said about them.
"""

import asyncio
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from lotse.core import spans, tracing
from lotse.core.auth import Principal
from lotse.core.errors import ValidationFailed
from lotse.llm.client import Message, ProviderError
from lotse.llm.embeddings import Embeddings
from lotse.llm.gateway import CallContext, Gateway, LLMRequest
from lotse.llm.prompts import Prompts
from lotse.llm.rerank import Reranker, RerankError
from lotse.modules.documents import service as documents
from lotse.modules.documents.service import SEARCH_K, SearchHit, SearchMode

log = logging.getLogger(__name__)

REWRITE_PROMPT = "rag/rewrite"  # listed in llm.prompts.REQUIRED, as are the two below
ANSWER_PROMPT = "rag/answer"
REPAIR_PROMPT = "rag/answer_repair"
_TURN_CHARS = 1000  # per history turn sent to the rewrite; long answers matter little there
_QUERY_CHARS = 500  # a longer "query" is an answer or a ramble, not a search query
_REWRITE_TOKENS = 128


# Tags that delimit the parts of a prompt's user message. Text that contains one is escaped
# so it cannot end its block early (spec section 14, untrusted-content wrapping).
_DELIMITER = re.compile(r"<(/?)(conversation|sources|question)>", re.IGNORECASE)


def _escape(text: str) -> str:
    return _DELIMITER.sub(r"<\\\1\2>", text)


@dataclass(frozen=True)
class Turn:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class Rewrite:
    query: str
    # Why the raw question was used, or None when the model's query was. Logged and, from
    # slice 8, put on the trace; evaluation compares the two.
    fallback: Literal["no_history", "timeout", "provider", "unusable"] | None


def _clip(text: str) -> str:
    return text if len(text) <= _TURN_CHARS else text[:_TURN_CHARS] + " [...]"


def rewrite_messages(prompt_text: str, question: str, history: Sequence[Turn]) -> list[Message]:
    conversation = "\n".join(f"{turn.role}: {_escape(_clip(turn.content))}" for turn in history)
    return [
        Message(role="system", content=prompt_text),
        Message(
            role="user",
            content=(
                f"<conversation>\n{conversation}\n</conversation>\n\n"
                f"<question>\n{_escape(question)}\n</question>"
            ),
        ),
    ]


def usable_query(text: str) -> str | None:
    """The model's reply as a query, or None: one non-empty line, quotes removed, short."""
    query = text.strip().strip("\"'“”„«»").strip()
    if not query or "\n" in query or len(query) > _QUERY_CHARS:
        return None
    return query


async def _rewrite(
    gateway: Gateway,
    prompts: Prompts,
    ctx: CallContext,
    question: str,
    history: Sequence[Turn],
    *,
    turns: int = 4,
    budget_seconds: float = 3.0,
) -> Rewrite:
    recent = list(history)[-turns:] if turns > 0 else []
    if not recent:
        return Rewrite(question, "no_history")
    prompt = prompts.get(REWRITE_PROMPT)
    request = LLMRequest(
        purpose="rag.rewrite",
        tier="cheap",
        messages=tuple(rewrite_messages(prompt.text, question, recent)),
        prompt_hash=prompt.hash,
        max_output_tokens=_REWRITE_TOKENS,
    )
    fields = {"tenant_id": str(ctx.tenant_id), "turns": len(recent)}
    try:
        async with asyncio.timeout(budget_seconds):
            completion = await gateway.complete(ctx, request)
    except TimeoutError:
        log.warning("query rewrite fell back", extra={**fields, "reason": "timeout"})
        return Rewrite(question, "timeout")
    except ProviderError as exc:
        log.warning(
            "query rewrite fell back",
            extra={**fields, "reason": "provider", "error": type(exc).__name__},
        )
        return Rewrite(question, "provider")
    query = usable_query(completion.text)
    if query is None:
        log.warning("query rewrite fell back", extra={**fields, "reason": "unusable"})
        return Rewrite(question, "unusable")
    return Rewrite(query, None)


async def rewrite(
    gateway: Gateway,
    prompts: Prompts,
    ctx: CallContext,
    question: str,
    history: Sequence[Turn],
    *,
    turns: int = 4,
    budget_seconds: float = 3.0,
) -> Rewrite:
    """A standalone search query for `question`, given the last `turns` of `history`.

    Never fails: without history the question already stands alone, and when the model is
    slow, down or answers something unusable, the raw question is searched instead.
    """
    with spans.span("rag.rewrite", {tracing.TENANT_ID: str(ctx.tenant_id)}) as current:
        result = await _rewrite(
            gateway, prompts, ctx, question, history, turns=turns, budget_seconds=budget_seconds
        )
        spans.set_attributes(current, {tracing.RAG_FALLBACK: result.fallback})
        return result


async def retrieve(
    session: AsyncSession,
    principal: Principal,
    embeddings: Embeddings,
    query: str,
    *,
    mode: SearchMode = "hybrid",
    collection_ids: Sequence[UUID] | None = None,
    k: int = SEARCH_K,
) -> list[SearchHit]:
    """The top `k` chunks for `query` the caller may read. Keyword mode embeds nothing."""
    principal.require("documents:read")  # before paying for an embedding
    attributes = {tracing.TENANT_ID: str(principal.tenant_id), tracing.RAG_MODE: mode}
    with spans.span("rag.retrieve", attributes) as current:
        vector = None if mode == "keyword" else await embeddings.query(query)
        hits = await documents.search(
            session, principal, query, vector, mode=mode, collection_ids=collection_ids, k=k
        )
        current.set_attribute(tracing.RAG_HITS, len(hits))
        return hits


@dataclass(frozen=True)
class Ranked:
    hit: SearchHit
    rerank_score: float | None  # None when the fused order was kept


@dataclass(frozen=True)
class Reranked:
    hits: list[Ranked]
    # Why the fused order was kept, or None when the reranker ordered the hits.
    fallback: Literal["off", "error", "timeout"] | None


def _fused(
    hits: Sequence[SearchHit], keep: int, fallback: Literal["off", "error", "timeout"]
) -> Reranked:
    return Reranked([Ranked(hit, None) for hit in hits[:keep]], fallback)


async def _rerank(
    reranker: Reranker | None,
    query: str,
    hits: Sequence[SearchHit],
    *,
    keep: int = 6,
    candidates: int = 10,
    budget_seconds: float = 2.5,
) -> Reranked:
    if keep > candidates:
        raise ValueError("keep must not exceed candidates")
    if reranker is None:
        return _fused(hits, keep, "off")
    pool = hits[:candidates]
    if not pool:
        return Reranked([], None)
    try:
        async with asyncio.timeout(budget_seconds):
            scores = await reranker.score(query, [hit.content for hit in pool])
    except TimeoutError:
        log.warning("rerank fell back", extra={"hits": len(pool), "reason": "timeout"})
        return _fused(hits, keep, "timeout")
    except RerankError as exc:
        log.warning(
            "rerank fell back", extra={"hits": len(pool), "reason": "error", "error": str(exc)}
        )
        return _fused(hits, keep, "error")
    if len(scores) != len(pool):
        log.warning("rerank fell back", extra={"hits": len(pool), "reason": "error"})
        return _fused(hits, keep, "error")
    # Stable: equal scores keep the fused order.
    order = sorted(range(len(pool)), key=lambda i: -scores[i])
    return Reranked([Ranked(pool[i], scores[i]) for i in order[:keep]], None)


async def rerank(
    reranker: Reranker | None,
    query: str,
    hits: Sequence[SearchHit],
    *,
    keep: int = 6,
    candidates: int = 10,
    budget_seconds: float = 2.5,
) -> Reranked:
    """The `keep` best of the first `candidates` hits by the cross-encoder, best first.

    Never fails: without a reranker, or when it errs or runs out of time, the first `keep`
    hits in fused order. Only `candidates` are scored because the cost grows with each pair
    (ADR 0010: about 0.16 s per 512-token pair on two CPU threads).
    """
    attributes = {tracing.RAG_HITS: len(hits), tracing.RAG_CANDIDATES: min(len(hits), candidates)}
    with spans.span("rag.rerank", attributes) as current:
        result = await _rerank(
            reranker, query, hits, keep=keep, candidates=candidates, budget_seconds=budget_seconds
        )
        top = result.hits[0].rerank_score if result.hits else None
        spans.set_attributes(
            current,
            {
                tracing.RAG_SOURCES: len(result.hits),
                tracing.RAG_FALLBACK: result.fallback,
                tracing.RAG_TOP_SCORE: top,
            },
        )
        return result


def abstain_reason(
    reranked: Reranked, threshold: float | None
) -> Literal["no_candidates", "low_score"] | None:
    """Why to answer "not in the sources" before generating, or None to go on.

    Without a threshold (not calibrated yet, slice 9) or without rerank scores (the fused
    order was kept), only an empty result abstains; the answer step's citation check still
    abstains when nothing can be grounded.
    """
    if not reranked.hits:
        return "no_candidates"
    top = reranked.hits[0].rerank_score
    if threshold is not None and top is not None and top < threshold:
        return "low_score"
    return None


# Answer: numbered sources in, JSON sentences with citations out, each citation checked.

_SOURCE_CHARS = 6000  # per source; chunks are far shorter, this only bounds a bad one
_ANSWER_TOKENS = 2048  # 12 sentences of 600 characters, plus the JSON around them
_BAD_REPLY_CHARS = 4000  # of the invalid reply, shown back to the model for the repair
_PROBLEMS = 10  # validation problems listed in the repair request
_FENCE = re.compile(r"^```(?:json)?\s*\n(.*)\n```$", re.DOTALL)

AbstainReason = Literal["no_candidates", "low_score", "not_in_sources"]


class Sentence(BaseModel):
    text: str = Field(max_length=600)
    citations: list[Annotated[str, Field(max_length=16)]] = Field(max_length=4)  # "S1"


class RagOutput(BaseModel):
    """What the model must reply. Its JSON schema goes with the request."""

    answerable: bool
    sentences: list[Sentence] = Field(max_length=12)


ANSWER_SCHEMA = RagOutput.model_json_schema()


@dataclass(frozen=True)
class Cited:
    text: str
    sources: tuple[SearchHit, ...]  # in the order the sentence cited them


@dataclass(frozen=True)
class Answer:
    sentences: tuple[Cited, ...]
    # Why no answer is given, or None. Before generation: no_candidates or low_score; after:
    # not_in_sources, when the model says so or no sentence survived validation.
    abstained: AbstainReason | None
    dropped: int  # sentences removed because a citation named no retrieved source
    repaired: bool  # the first reply was invalid and a repair call was made

    @classmethod
    def abstain(
        cls, reason: AbstainReason, *, dropped: int = 0, repaired: bool = False
    ) -> "Answer":
        return cls((), reason, dropped, repaired)


def source_label(index: int) -> str:
    return f"S{index + 1}"


def answer_messages(prompt_text: str, question: str, hits: Sequence[SearchHit]) -> list[Message]:
    blocks = []
    for i, hit in enumerate(hits):
        where = f"{hit.title} > {hit.heading_path}" if hit.heading_path else hit.title
        blocks.append(
            f"[{source_label(i)}] {_escape(where)}\n{_escape(hit.content[:_SOURCE_CHARS])}"
        )
    sources = "\n\n".join(blocks)
    return [
        Message(role="system", content=prompt_text),
        Message(
            role="user",
            content=(
                f"<sources>\n{sources}\n</sources>\n\n<question>\n{_escape(question)}\n</question>"
            ),
        ),
    ]


def parse_output(text: str) -> RagOutput:
    """The model's reply as RagOutput. One surrounding code fence is tolerated: small models
    add it even when told not to. Raises ValidationError."""
    stripped = text.strip()
    fenced = _FENCE.match(stripped)
    return RagOutput.model_validate_json(fenced.group(1) if fenced else stripped)


def problems(exc: ValidationError) -> str:
    """Where the reply went wrong, for the repair request. Locations and messages only: the
    rejected values are the model's own text and add nothing."""
    lines = []
    for error in exc.errors()[:_PROBLEMS]:  # "loc" and "msg" only, never "input"
        where = ".".join(str(part) for part in error["loc"]) or "reply"
        lines.append(f"- {where}: {error['msg']}")
    return "\n".join(lines)


def _label(citation: str) -> str:
    return citation.strip().strip("[]").strip().upper()  # "[s2] " -> "S2"


def validate_citations(output: RagOutput, hits: Sequence[SearchHit]) -> tuple[list[Cited], int]:
    """The sentences whose every citation names a retrieved source, and how many were not.
    A sentence without text or without any citation is not kept either."""
    by_label = {source_label(i): hit for i, hit in enumerate(hits)}
    kept: list[Cited] = []
    for sentence in output.sentences:
        text = sentence.text.strip()
        labels = list(dict.fromkeys(_label(c) for c in sentence.citations))
        if text and labels and all(label in by_label for label in labels):
            kept.append(Cited(text, tuple(by_label[label] for label in labels)))
    return kept, len(output.sentences) - len(kept)


async def _answer(
    gateway: Gateway,
    prompts: Prompts,
    ctx: CallContext,
    question: str,
    reranked: Reranked,
    *,
    threshold: float | None = None,
) -> Answer:
    early = abstain_reason(reranked, threshold)
    fields = {"tenant_id": str(ctx.tenant_id), "sources": len(reranked.hits)}
    if early is not None:
        log.info("rag answer", extra={**fields, "abstained": early})
        return Answer.abstain(early)
    hits = [ranked.hit for ranked in reranked.hits]
    prompt = prompts.get(ANSWER_PROMPT)
    messages = answer_messages(prompt.text, question, hits)
    request = LLMRequest(
        purpose="rag.answer",
        tier="strong",
        messages=tuple(messages),
        prompt_hash=prompt.hash,
        max_output_tokens=_ANSWER_TOKENS,
        json_schema=ANSWER_SCHEMA,
    )
    reply = (await gateway.complete(ctx, request)).text
    repaired = False
    try:
        output = parse_output(reply)
    except ValidationError as exc:
        repaired = True
        log.warning("rag answer invalid, repairing", extra={**fields, "errors": exc.error_count()})
        repair = prompts.get(REPAIR_PROMPT)
        retry = request.model_copy(
            update={
                "purpose": "rag.answer.repair",
                "prompt_hash": repair.hash,
                "messages": (
                    *messages,
                    Message(role="assistant", content=reply[:_BAD_REPLY_CHARS]),
                    Message(
                        role="user",
                        content=f"{repair.text}\n\n<problems>\n{problems(exc)}\n</problems>",
                    ),
                ),
            }
        )
        try:
            output = parse_output((await gateway.complete(ctx, retry)).text)
        except ValidationError as again:
            log.warning(
                "rag answer invalid after repair", extra={**fields, "errors": again.error_count()}
            )
            raise ValidationFailed("rag answer invalid after one repair") from None
    with spans.span("rag.citations", {tracing.RAG_SENTENCES: len(output.sentences)}) as check:
        kept, dropped = validate_citations(output, hits)
        check.set_attributes({tracing.RAG_KEPT: len(kept), tracing.RAG_DROPPED: dropped})
    counts = {**fields, "sentences": len(output.sentences), "kept": len(kept), "dropped": dropped}
    if not output.answerable or not kept:
        log.info(
            "rag answer", extra={**counts, "abstained": "not_in_sources", "repaired": repaired}
        )
        return Answer.abstain("not_in_sources", dropped=dropped, repaired=repaired)
    log.info("rag answer", extra={**counts, "abstained": None, "repaired": repaired})
    return Answer(tuple(kept), None, dropped, repaired)


async def answer(
    gateway: Gateway,
    prompts: Prompts,
    ctx: CallContext,
    question: str,
    reranked: Reranked,
    *,
    threshold: float | None = None,
) -> Answer:
    """An answer to `question` from the reranked hits, every sentence citing them, or an
    abstention. Raises ValidationFailed when the reply is unusable twice, and lets provider
    errors through: a request the model cannot serve is not repaired."""
    attributes: spans.Attributes = {
        tracing.TENANT_ID: str(ctx.tenant_id),
        tracing.RAG_SOURCES: len(reranked.hits),
    }
    with spans.span("rag.answer", attributes) as current:
        result = await _answer(gateway, prompts, ctx, question, reranked, threshold=threshold)
        spans.set_attributes(
            current,
            {
                tracing.RAG_KEPT: len(result.sentences),
                tracing.RAG_DROPPED: result.dropped,
                tracing.RAG_ABSTAINED: result.abstained,
                tracing.RAG_REPAIRED: result.repaired,
            },
        )
        return result
