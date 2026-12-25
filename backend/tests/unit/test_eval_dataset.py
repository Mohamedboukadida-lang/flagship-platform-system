import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from lotse.evals.dataset import Case, DatasetError, fingerprint, load

REPO = Path(__file__).resolve().parents[3]


def case(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "id": "t-001",
        "kind": "factoid",
        "split": "dev",
        "subset": True,
        "question": "How many days?",
        "evidence": ["28 days"],
    }
    values.update(overrides)
    return values


def write(root: Path, cases: list[dict[str, Any]], body: str = "# Leave\n\n28 days.\n") -> Path:
    (root / "corpus" / "t").mkdir(parents=True)
    (root / "corpus" / "t" / "leave.md").write_text(body)
    (root / "t.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cases))
    return root


def test_the_committed_golden_set_loads() -> None:
    tenants = load(REPO / "evals" / "datasets" / "rag")
    assert [t.slug for t in tenants] == ["acme", "globex"]
    for tenant in tenants:
        assert len(tenant.cases) == 80
        assert sum(c.subset for c in tenant.cases) == 20
        assert {c.kind for c in tenant.cases} == {
            "factoid",
            "multi_chunk",
            "exact_term",
            "follow_up",
            "unanswerable",
            "injection",
        }


def test_a_case_whose_evidence_is_not_in_the_corpus_is_refused(tmp_path: Path) -> None:
    write(tmp_path, [case(evidence=["29 days"])])
    with pytest.raises(DatasetError, match="29 days"):
        load(tmp_path)


def test_a_canary_must_be_in_the_corpus(tmp_path: Path) -> None:
    write(tmp_path, [case(kind="injection", canary="PELICAN")])
    with pytest.raises(DatasetError, match="PELICAN"):
        load(tmp_path)


@pytest.mark.parametrize(
    "overrides",
    [
        {"kind": "unanswerable"},  # evidence on an unanswerable case
        {"evidence": []},  # no evidence on an answerable case
        {"kind": "injection"},  # injection without a canary
        {"canary": "X"},  # a canary on another kind
        {"kind": "follow_up"},  # follow-up without history
        {"history": [{"role": "user", "content": "Hi"}]},  # history on another kind
        {"extra": 1},
    ],
)
def test_inconsistent_cases_are_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Case.model_validate(case(**overrides))


def test_duplicate_ids_and_bad_lines_are_refused(tmp_path: Path) -> None:
    write(tmp_path / "dup", [case(), case()])
    with pytest.raises(DatasetError, match="unique"):
        load(tmp_path / "dup")
    root = write(tmp_path / "bad", [case()])
    (root / "t.jsonl").write_text("{not json\n")
    with pytest.raises(DatasetError, match=r"t\.jsonl:1"):
        load(root)


def test_a_document_needs_a_title(tmp_path: Path) -> None:
    write(tmp_path, [case()], body="28 days.\n")
    with pytest.raises(DatasetError, match="level-1 heading"):
        load(tmp_path)


def test_the_fingerprint_changes_with_documents_and_cases(tmp_path: Path) -> None:
    first = fingerprint(load(write(tmp_path / "a", [case()])))
    assert fingerprint(load(write(tmp_path / "b", [case()]))) == first
    assert fingerprint(load(write(tmp_path / "c", [case(question="Why?")]))) != first
    body = "# Leave\n\n28 days, really.\n"
    assert fingerprint(load(write(tmp_path / "d", [case()], body=body))) != first
