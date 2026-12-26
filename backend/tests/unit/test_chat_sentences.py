"""Sentence boundaries of a stored answer, so history can place citations per sentence."""

from lotse.modules.chat.service import sentence_ends, split_sentences


def test_ends_and_split_round_trip() -> None:
    texts = ["Staff get two days per month.", "It accrues monthly."]
    content = " ".join(texts)
    assert sentence_ends(texts) == [29, 49]
    assert split_sentences(content, sentence_ends(texts)) == texts


def test_text_beyond_ascii_keeps_its_boundaries() -> None:
    texts = ["Urlaub für Teilzeit: anteilig.", "Ein Tag ≈ 8 Stunden 🙂.", "Ende."]
    content = " ".join(texts)
    assert split_sentences(content, sentence_ends(texts)) == texts


def test_one_sentence_and_none() -> None:
    assert split_sentences("Only one.", sentence_ends(["Only one."])) == ["Only one."]
    assert sentence_ends([]) == []
    assert split_sentences("I could not find an answer.", []) == []


def test_a_message_stored_without_boundaries_has_no_sentences() -> None:
    # User messages, and answers stored before boundaries were recorded.
    assert split_sentences("Staff get two days per month.", []) == []
    assert split_sentences("A question?", None) == []
