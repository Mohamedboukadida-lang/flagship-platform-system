"""A deterministic stand-in for the embedding endpoint, for tests and offline development.

Vectors are hashed bags of words: texts that share words are closer than texts that do not,
so retrieval tests rank sensibly without a model. Not a substitute for evaluation.
"""

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from hashlib import sha256

from lotse.llm.embeddings import EMBEDDING_DIMENSIONS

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
