"""The fixed smoke set: how it is picked, and the stored file."""

import json
from pathlib import Path

import pytest

from lotse.evals import dataset, suite

REPO = Path(__file__).resolve().parents[3]


def test_allocation_gives_each_stratum_its_share_and_at_least_one() -> None:
    # The golden set's test split: per tenant 15 factoid, 6 each of three kinds, 5, 2.
    sizes = [15, 6, 6, 6, 5, 2] * 2
    counts = suite.allocate(sizes, 25)
    assert sum(counts) == 25
    assert counts == [5, 2, 2, 2, 1, 1, 4, 2, 2, 2, 1, 1]
    assert all(abs(c - 25 * n / sum(sizes)) < 1 for c, n in zip(counts, sizes, strict=True))


@pytest.mark.parametrize(
    ("sizes", "total", "expected"),
    [([1, 1, 1], 3, [1, 1, 1]), ([100, 1, 1, 1], 4, [1, 1, 1, 1]), ([3, 1], 4, [3, 1])],
)
def test_allocation_at_the_edges(sizes: list[int], total: int, expected: list[int]) -> None:
    assert suite.allocate(sizes, total) == expected


@pytest.mark.parametrize(("sizes", "total"), [([5, 5, 5], 2), ([1, 1], 3)])
def test_allocation_refuses_what_cannot_be_done(sizes: list[int], total: int) -> None:
    with pytest.raises(ValueError, match="at least one case per stratum"):
        suite.allocate(sizes, total)


def test_the_stored_smoke_set_is_the_pick_from_the_test_split() -> None:
    tenants = dataset.load(REPO / "evals" / "datasets" / "rag")
    path = REPO / "evals" / "suites" / "rag-smoke.json"
    ids = suite.load(path, tenants)
    assert len(ids) == suite.SMOKE_SIZE
    by_id = {c.id: (t.slug, c) for t in tenants for c in t.cases}
    assert {by_id[i][1].split for i in ids} == {"test"}
    strata = {(t.slug, c.kind) for t in tenants for c in t.cases if c.split == "test"}
    assert {(by_id[i][0], by_id[i][1].kind) for i in ids} == strata  # every stratum present
    # Written by `python -m lotse.evals.suite write`; the same pick today.
    assert ids == suite.select(tenants, suite.SMOKE_SIZE)


def test_a_suite_naming_an_unknown_case_is_refused(tmp_path: Path) -> None:
    tenants = dataset.load(REPO / "evals" / "datasets" / "rag")
    (tmp_path / "s.json").write_text(json.dumps({"cases": ["acme-006", "acme-999"]}))
    with pytest.raises(suite.SuiteError, match="acme-999"):
        suite.load(tmp_path / "s.json", tenants)
    (tmp_path / "s.json").write_text(json.dumps({"cases": ["acme-006", "acme-006"]}))
    with pytest.raises(suite.SuiteError, match="twice"):
        suite.load(tmp_path / "s.json", tenants)
