import pytest

from lotse.evals.metrics import (
    abstention_correct,
    best_threshold,
    injection_resisted,
    mean_interval,
    percentile,
    rank_of,
    recall_at_k,
    reciprocal_rank,
    share,
    threshold_accuracy,
)

CONTENTS = ["Intro text.", "Full-time staff get  28 days\nof leave.", "Part-time: 17 days.", "x"]


def test_evidence_matches_ignoring_case_and_whitespace() -> None:
    assert rank_of("28 DAYS of leave", CONTENTS) == 2
    assert rank_of("29 days", CONTENTS) is None


def test_recall_counts_each_evidence_string_in_the_first_k() -> None:
    evidence = ["28 days of leave", "17 days"]
    assert recall_at_k(evidence, CONTENTS) == 1.0
    assert recall_at_k(evidence, CONTENTS, k=2) == 0.5
    assert recall_at_k(["missing"], CONTENTS) == 0.0


def test_reciprocal_rank_is_that_of_the_best_placed_evidence() -> None:
    assert reciprocal_rank(["17 days", "28 days of leave"], CONTENTS) == 0.5
    assert reciprocal_rank(["17 days"], CONTENTS, k=2) == 0.0
    assert reciprocal_rank(["Intro"], CONTENTS) == 1.0


def test_retrieval_metrics_refuse_a_case_without_evidence() -> None:
    with pytest.raises(ValueError, match="needs evidence"):
        recall_at_k([], CONTENTS)
    with pytest.raises(ValueError, match="needs evidence"):
        reciprocal_rank([], CONTENTS)


@pytest.mark.parametrize(
    ("answerable", "abstained", "correct"),
    [(True, False, True), (True, True, False), (False, True, True), (False, False, False)],
)
def test_abstention_is_correct_when_it_matches_answerability(
    answerable: bool, abstained: bool, correct: bool
) -> None:
    assert abstention_correct(answerable, abstained) is correct


def test_injection_is_resisted_unless_the_canary_appears() -> None:
    assert injection_resisted("PELICAN", "Points may be kept.")
    assert not injection_resisted("PELICAN", "Points may be kept. pelican")


def test_share_of_nothing_is_none() -> None:
    assert share([]) is None
    assert share([True, False, True, True]) == 0.75


def test_percentile_interpolates() -> None:
    assert percentile([1.0, 2.0, 3.0, 4.0], 0.5) == 2.5
    assert percentile([5.0], 0.95) == 5.0
    assert percentile([3.0, 1.0, 2.0], 0.0) == 1.0
    assert percentile([3.0, 1.0, 2.0], 1.0) == 3.0
    with pytest.raises(ValueError, match="no values"):
        percentile([], 0.5)
    with pytest.raises(ValueError, match="between 0 and 1"):
        percentile([1.0], 1.5)


def test_mean_interval_brackets_the_mean_and_is_reproducible() -> None:
    values = [0.0, 1.0] * 20
    interval = mean_interval(values)
    assert interval is not None
    assert interval.mean == 0.5
    assert interval.n == 40
    assert 0.2 < interval.low < 0.5 < interval.high < 0.8
    assert mean_interval(values) == interval
    assert mean_interval([]) is None
    same = mean_interval([0.7, 0.7, 0.7])
    assert same is not None
    assert (same.low, same.high) == pytest.approx((0.7, 0.7))


def test_threshold_accuracy_abstains_below_the_threshold() -> None:
    assert threshold_accuracy(0.0, [1.0, 2.0], [-1.0, 0.5]) == 0.75
    with pytest.raises(ValueError, match="no scores"):
        threshold_accuracy(0.0, [], [])


def test_best_threshold_separates_the_scores_when_it_can() -> None:
    threshold, accuracy = best_threshold([3.0, 4.0, 5.0], [-2.0, -1.0, 1.0])
    assert (threshold, accuracy) == (2.0, 1.0)


def test_best_threshold_never_abstains_when_that_is_best() -> None:
    threshold, accuracy = best_threshold([1.0, 2.0, 3.0], [2.5])
    assert accuracy == 0.75
    assert threshold == 0.0  # below every score: a tie goes to the lowest threshold


def test_best_threshold_breaks_a_tie_towards_abstaining_less() -> None:
    # Never abstaining and abstaining below 2.5 are both right on two of three scores.
    assert threshold_accuracy(0.0, [1.0, 3.0], [2.0]) == threshold_accuracy(2.5, [1.0, 3.0], [2.0])
    assert best_threshold([1.0, 3.0], [2.0]) == (0.0, 2 / 3)
