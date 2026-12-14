"""Split parsed sections into retrieval chunks (spec section 8, step 6).

Structure first, then a token budget: a chunk never spans two sections, paragraphs are
packed up to TARGET_TOKENS, and a paragraph is cut only when it alone is over the target,
at sentence ends where possible. Consecutive chunks of one section share up to
OVERLAP_TOKENS of whole tail sentences, so a fact on a boundary is retrievable from both.
"""

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from hashlib import sha256

from lotse.modules.ingestion.parse import Section, UnsupportedFile

TARGET_TOKENS = 400
OVERLAP_TOKENS = 60
MAX_CHUNKS = 5_000  # spec section 8: bounded index growth

CountTokens = Callable[[str], int]

_TOKEN = re.compile(r"\w+|[^\w\s]")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def count_tokens(text: str) -> int:
    """Words and punctuation marks. An approximation: a subword tokenizer counts more for
    rare words, so the target sits well below the model's context (ADR 0005)."""
    return len(_TOKEN.findall(text))


@dataclass(frozen=True, slots=True)
class Chunk:
    ordinal: int
    heading_path: str
    content: str
    token_count: int
    content_hash: bytes  # sha256 of heading path and content: unchanged chunks keep it


def chunk_document(sections: Iterable[Section], count: CountTokens = count_tokens) -> list[Chunk]:
    chunks: list[Chunk] = []
    for section in sections:
        buffer: list[str] = []
        size = 0
        for part in split_oversized(section.paragraphs, TARGET_TOKENS, count):
            n = count(part)
            if buffer and size + n > TARGET_TOKENS:
                chunks.append(_make(len(chunks), section.heading_path, buffer, count))
                buffer = tail_sentences(buffer, OVERLAP_TOKENS, count)
                size = sum(count(p) for p in buffer)
            buffer.append(part)
            size += n
        if buffer:
            chunks.append(_make(len(chunks), section.heading_path, buffer, count))
        if len(chunks) > MAX_CHUNKS:
            raise UnsupportedFile(f"the document is longer than {MAX_CHUNKS} chunks")
    return chunks


def split_oversized(paragraphs: Iterable[str], target: int, count: CountTokens) -> Iterator[str]:
    """Paragraphs as they are, except that one over the target becomes several parts of at
    most the target: whole sentences where possible, then whole words, then characters."""
    for paragraph in paragraphs:
        if count(paragraph) <= target:
            yield paragraph
            continue
        for sentence in _SENTENCE_END.split(paragraph):
            if count(sentence) <= target:
                yield sentence
            else:
                yield from _pack(_words(sentence, target, count), target, count, " ")


def _pack(parts: Iterable[str], target: int, count: CountTokens, separator: str) -> Iterator[str]:
    buffer: list[str] = []
    for part in parts:
        if buffer and count(separator.join([*buffer, part])) > target:
            yield separator.join(buffer)
            buffer = []
        buffer.append(part)
    if buffer:
        yield separator.join(buffer)


def _words(sentence: str, target: int, count: CountTokens) -> Iterator[str]:
    for word in sentence.split():
        yield from _cut(word, target, count)


def _cut(text: str, target: int, count: CountTokens) -> Iterator[str]:
    """A single word over the target (a long run of symbols) is halved until it fits."""
    if count(text) <= target or len(text) == 1:
        yield text
        return
    middle = len(text) // 2
    yield from _cut(text[:middle], target, count)
    yield from _cut(text[middle:], target, count)


def tail_sentences(parts: list[str], budget: int, count: CountTokens) -> list[str]:
    """The last whole sentences of the parts, at most `budget` tokens, as one part. Empty
    when the last sentence alone is over the budget."""
    sentences = [s for part in parts for s in _SENTENCE_END.split(part.strip())]
    tail: list[str] = []
    for sentence in reversed(sentences):
        if count(" ".join([sentence, *tail])) > budget:
            break
        tail.insert(0, sentence)
    return [" ".join(tail)] if tail else []


def _make(ordinal: int, heading_path: str, parts: list[str], count: CountTokens) -> Chunk:
    content = "\n\n".join(parts).strip()
    digest = sha256(f"{heading_path}\n{content}".encode()).digest()
    return Chunk(ordinal, heading_path, content, count(content), digest)
