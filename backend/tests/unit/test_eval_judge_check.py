from pathlib import Path

import pytest

from lotse.evals.judge_check import agreement, load

LABELS = Path(__file__).resolve().parents[3] / "evals" / "datasets" / "judge" / "faithfulness.jsonl"


def test_agreement_counts_kept_caught_and_unusable_verdicts() -> None:
    result = agreement([True, True, False, False, True], [True, False, False, None, None])
    assert result == {
        "items": 5,
        "accuracy": 2 / 5,
        "supported_kept": 1 / 3,
        "unsupported_caught": 1 / 2,
    }


def test_agreement_needs_one_verdict_per_label() -> None:
    with pytest.raises(ValueError, match="one verdict per label"):
        agreement([True], [])


def test_the_committed_labels_load_and_cover_both_answers() -> None:
    items = load(LABELS)
    assert len(items) == 45
    assert {i.split for i in items} == {"dev", "test"}
    assert all(not i.supported for i in items if i.origin == "perturbed")
    assert any(i.supported for i in items)
    assert any(not i.supported for i in items)
