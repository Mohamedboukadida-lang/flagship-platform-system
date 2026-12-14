from hashlib import sha256

import pytest

from lotse.modules.ingestion import chunk as chunking
from lotse.modules.ingestion.chunk import (
    OVERLAP_TOKENS,
    TARGET_TOKENS,
    chunk_document,
    count_tokens,
    split_oversized,
    tail_sentences,
)
from lotse.modules.ingestion.parse import Section, UnsupportedFile


def words(n: int, word: str = "word") -> str:
    """A sentence of exactly n tokens: n - 1 words and a full stop."""
    return " ".join([word] * (n - 1)) + "."


def test_tokens_are_words_and_punctuation() -> None:
    assert count_tokens("Leave: 2.5 days/month, paid!") == 11
    assert count_tokens("") == 0


def test_small_sections_become_one_chunk_each_and_never_merge() -> None:
    sections = [
        Section("Handbook > Leave", ("Two days a month.", "Paid.")),
        Section("Handbook > Pay", ("Monthly.",)),
    ]
    chunks = chunk_document(sections)
    assert [(c.ordinal, c.heading_path, c.content) for c in chunks] == [
        (0, "Handbook > Leave", "Two days a month.\n\nPaid."),
        (1, "Handbook > Pay", "Monthly."),
    ]
    assert chunks[0].token_count == 7
    assert (
        chunks[0].content_hash == sha256(b"Handbook > Leave\nTwo days a month.\n\nPaid.").digest()
    )


def test_a_heading_only_section_yields_no_chunk() -> None:
    chunks = chunk_document([Section("Policies", ()), Section("Policies > Leave", ("Text.",))])
    assert [(c.ordinal, c.heading_path) for c in chunks] == [(0, "Policies > Leave")]


def test_the_hash_depends_on_the_heading_so_moved_text_is_re_embedded() -> None:
    a, b = chunk_document([Section("A", ("Same text.",)), Section("B", ("Same text.",))])
    assert a.content == b.content
    assert a.content_hash != b.content_hash


def test_paragraphs_are_packed_up_to_the_target_with_sentence_overlap() -> None:
    first = words(150)
    tail = "The tail sentence."  # 4 tokens: carried into the next chunk as overlap
    second = words(200) + " " + tail
    third = words(100)
    chunks = chunk_document([Section("S", (first, second, third))])
    assert [c.content for c in chunks] == [
        f"{first}\n\n{second}",
        f"{tail}\n\n{third}",
    ]
    assert all(c.token_count <= TARGET_TOKENS for c in chunks)


def test_overlap_never_crosses_into_the_next_section() -> None:
    chunks = chunk_document([Section("A", (words(300), words(300))), Section("B", ("Short.",))])
    assert [c.heading_path for c in chunks] == ["A", "A", "B"]
    assert chunks[2].content == "Short."


def test_an_oversized_paragraph_is_cut_at_sentence_ends() -> None:
    sentences = [words(150, f"s{i}") for i in range(5)]  # 750 tokens in one paragraph
    chunks = chunk_document([Section("Long", (" ".join(sentences),))])
    assert len(chunks) == 3
    assert all(c.token_count <= TARGET_TOKENS + OVERLAP_TOKENS for c in chunks)
    # Every sentence survives whole, and no chunk starts or ends mid-sentence.
    text = "\n\n".join(c.content for c in chunks)
    for sentence in sentences:
        assert sentence in text
    for c in chunks:
        assert c.content.endswith(".")


def test_a_sentence_over_the_target_is_cut_between_words() -> None:
    sentence = words(1000)
    parts = list(split_oversized([sentence], TARGET_TOKENS, count_tokens))
    assert [count_tokens(p) for p in parts] == [400, 400, 200]
    assert " ".join(parts) == sentence


def test_a_word_over_the_target_is_cut_between_characters() -> None:
    symbols = "!" * 1000
    parts = list(split_oversized([symbols], TARGET_TOKENS, count_tokens))
    assert "".join(parts) == symbols
    assert all(0 < count_tokens(p) <= TARGET_TOKENS for p in parts)


def test_tail_sentences_keep_whole_sentences_within_the_budget() -> None:
    assert tail_sentences(["One two three. Four five. Six."], 5, count_tokens) == [
        "Four five. Six."
    ]
    assert tail_sentences([words(61)], OVERLAP_TOKENS, count_tokens) == []
    assert tail_sentences(["A b.", "C d."], 10, count_tokens) == ["A b. C d."]


def test_more_chunks_than_the_limit_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunking, "MAX_CHUNKS", 2)
    with pytest.raises(UnsupportedFile, match="longer than 2 chunks"):
        chunk_document([Section(str(i), ("Text.",)) for i in range(3)])
    assert len(chunk_document([Section(str(i), ("Text.",)) for i in range(2)])) == 2


def test_a_custom_token_counter_is_used() -> None:
    chunks = chunk_document([Section("S", ("a" * 10,))], count=len)
    assert chunks[0].token_count == 10
