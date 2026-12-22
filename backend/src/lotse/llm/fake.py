"""Deterministic stand-ins for the model endpoints, for tests and offline development.

Embedding vectors are hashed bags of words: texts that share words are closer than texts that
do not, so retrieval tests rank sensibly without a model. Chat answers are scripted. Neither
is a substitute for evaluation.
"""

import asyncio
import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any

from lotse.llm.client import Completion, Message, Usage
from lotse.llm.embeddings import EMBEDDING_DIMENSIONS
from lotse.llm.ledger import LedgerEntry

_WORD = re.compile(r"\w+")


@dataclass
class FakeEmbeddingClient:
    dimensions: int = EMBEDDING_DIMENSIONS
    # Raised, in order, by the next calls instead of answering: simulates an outage.
    failures: list[Exception] = field(default_factory=list)
    # (model, number of texts) for every call that answered.
    calls: list[tuple[str, int]] = field(default_factory=list)

    async def embed(self, model: str, texts: Sequence[str]) -> list[list[float]]:
        if self.failures:
            raise self.failures.pop(0)
        self.calls.append((model, len(texts)))
        return [self.vector(text) for text in texts]

    def vector(self, text: str) -> list[float]:
        values = [0.0] * self.dimensions
        for word in _WORD.findall(text.lower()):
            digest = sha256(word.encode()).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimensions
            values[index] += 1.0 if digest[4] & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in values))
        if norm == 0:
            # No words, or words that cancel out: a fixed unit vector, never a zero one.
            values[0], norm = 1.0, 1.0
        return [v / norm for v in values]


@dataclass(frozen=True)
class ChatCall:
    model: str
    messages: tuple[Message, ...]
    max_output_tokens: int
    temperature: float
    json_schema: Mapping[str, Any] | None


@dataclass
class FakeChatClient:
    """Answers with `replies` in order; an exception in the list is raised instead. When the
    list is used up, `default` answers from the messages, if set; otherwise the call fails."""

    replies: list[str | Exception] = field(default_factory=list)
    default: Callable[[Sequence[Message]], str] | None = None
    finish_reason: str = "stop"
    # Every call, answered or not, in order.
    calls: list[ChatCall] = field(default_factory=list)

    async def complete(
        self,
        model: str,
        messages: Sequence[Message],
        *,
        max_output_tokens: int = 1024,
        temperature: float = 0.0,
        json_schema: Mapping[str, Any] | None = None,
    ) -> Completion:
        self.calls.append(
            ChatCall(model, tuple(messages), max_output_tokens, temperature, json_schema)
        )
        if self.replies:
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
        elif self.default is not None:
            reply = self.default(messages)
        else:
            raise LookupError("FakeChatClient has no reply left")
        return Completion(
            text=reply,
            model=model,
            usage=Usage(
                input_tokens=sum(_tokens(m.content) for m in messages),
                output_tokens=_tokens(reply),
            ),
            finish_reason=self.finish_reason,
        )


@dataclass
class FakeLedger:
    """Keeps ledger entries in memory, in order."""

    entries: list[LedgerEntry] = field(default_factory=list)

    async def record(self, entry: LedgerEntry) -> None:
        self.entries.append(entry)


@dataclass
class FakeReranker:
    """Scores a passage by the share of the question's words it contains. `failures` are
    raised by the next calls, in order; `delay` makes every call that long."""

    failures: list[Exception] = field(default_factory=list)
    delay: float = 0.0
    calls: list[tuple[str, int]] = field(default_factory=list)

    async def score(self, query: str, passages: Sequence[str]) -> list[float]:
        self.calls.append((query, len(passages)))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.failures:
            raise self.failures.pop(0)
        words = set(_WORD.findall(query.lower()))
        return [
            len(words & set(_WORD.findall(p.lower()))) / len(words) if words else 0.0
            for p in passages
        ]


def _tokens(text: str) -> int:
    return len(_WORD.findall(text))
