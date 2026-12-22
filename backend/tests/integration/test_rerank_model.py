"""The real reranker model (ADR 0010), when it is on disk.

Opt in with LOTSE_TEST_RERANK_MODEL_DIR=models/rerank after `make models`. CI fetches the
model and runs these; without it they are skipped, and unit tests cover the wrapper against
tiny models built in the test.
"""

import os
from pathlib import Path

import pytest

from lotse.llm.rerank import CrossEncoder

MODEL_DIR = os.environ.get("LOTSE_TEST_RERANK_MODEL_DIR")

pytestmark = pytest.mark.skipif(
    not MODEL_DIR, reason="opt-in: set LOTSE_TEST_RERANK_MODEL_DIR to a fetched model"
)

DE_QUESTION = "Wie viele Urlaubstage bekommen Teilzeitkräfte?"
DE_RELEVANT = (
    "Teilzeitkräfte erhalten Urlaub anteilig zu ihren Arbeitstagen: wer drei Tage pro Woche "
    "arbeitet, hat 15 Urlaubstage im Jahr."
)
DE_UNRELATED = "Die Kantine ist montags bis freitags von 11:30 bis 14:00 Uhr geöffnet."

EN_QUESTION = "How long does parental leave last?"
EN_RELEVANT = "Parental leave lasts up to twelve months and can be split between both parents."
EN_UNRELATED = "Expense reports are due on the fifth working day of each month."


@pytest.fixture(scope="module")
def encoder() -> CrossEncoder:
    assert MODEL_DIR is not None
    return CrossEncoder(Path(MODEL_DIR))


def test_a_german_question_ranks_its_passage_first(encoder: CrossEncoder) -> None:
    relevant, unrelated = encoder.score_batch(DE_QUESTION, [DE_RELEVANT, DE_UNRELATED])
    assert relevant > unrelated


def test_an_english_question_ranks_its_passage_first(encoder: CrossEncoder) -> None:
    unrelated, relevant = encoder.score_batch(EN_QUESTION, [EN_UNRELATED, EN_RELEVANT])
    assert relevant > unrelated


def test_an_english_question_finds_a_german_passage(encoder: CrossEncoder) -> None:
    # Mixed corpora: the question and the document need not share a language.
    relevant, unrelated = encoder.score_batch(
        "How many vacation days do part-time employees get?", [DE_RELEVANT, DE_UNRELATED]
    )
    assert relevant > unrelated


def test_thirty_long_passages_score_in_one_batch(encoder: CrossEncoder) -> None:
    passages = [f"{DE_UNRELATED} " * 40] * 29 + [DE_RELEVANT]  # past 512 tokens: truncated
    scores = encoder.score_batch(DE_QUESTION, passages)
    assert len(scores) == 30
    assert max(range(30), key=scores.__getitem__) == 29
