"""Retrieval for document questions (spec section 10): query rewrite, then search.

The search itself is `documents.service.search`, which owns the tables it reads; this module
decides what to search for and how. Reranking (slice 6) and answering (slice 7) follow.
"""

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from lotse.core.auth import Principal
from lotse.llm.client import Message, ProviderError
from lotse.llm.embeddings import Embeddings
from lotse.llm.gateway import CallContext, Gateway, LLMRequest
from lotse.llm.prompts import Prompts
from lotse.modules.documents import service as documents
from lotse.modules.documents.service import SEARCH_K, SearchHit, SearchMode

log = logging.getLogger(__name__)

REWRITE_PROMPT = "rag/rewrite"  # listed in llm.prompts.REQUIRED
_TURN_CHARS = 1000  # per history turn sent to the rewrite; long answers matter little there
_QUERY_CHARS = 500  # a longer "query" is an answer or a ramble, not a search query
_REWRITE_TOKENS = 128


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
    conversation = "\n".join(f"{turn.role}: {_clip(turn.content)}" for turn in history)
    return [
        Message(role="system", content=prompt_text),
        Message(
            role="user",
            content=(
                f"<conversation>\n{conversation}\n</conversation>\n\n"
                f"<question>\n{question}\n</question>"
            ),
        ),
    ]


def usable_query(text: str) -> str | None:
    """The model's reply as a query, or None: one non-empty line, quotes removed, short."""
    query = text.strip().strip("\"'“”„«»").strip()
    if not query or "\n" in query or len(query) > _QUERY_CHARS:
        return None
    return query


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
    vector = None if mode == "keyword" else await embeddings.query(query)
    return await documents.search(
        session, principal, query, vector, mode=mode, collection_ids=collection_ids, k=k
    )
