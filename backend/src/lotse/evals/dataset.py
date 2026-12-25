"""The golden set on disk: `<root>/corpus/<tenant>/*.md` and `<root>/<tenant>.jsonl`."""

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from lotse.evals.metrics import normalize

Kind = Literal["factoid", "multi_chunk", "exact_term", "follow_up", "unanswerable", "injection"]
KINDS: tuple[Kind, ...] = (
    "factoid",
    "multi_chunk",
    "exact_term",
    "follow_up",
    "unanswerable",
    "injection",
)


class DatasetError(Exception):
    """The golden set does not fit its layout, or a case does not fit its corpus."""


class HistoryTurn(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)


class Case(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9-]+$")
    kind: Kind
    split: Literal["dev", "test"]  # dev tunes settings, test reports them
    subset: bool  # in the smaller set that every mode generates for
    history: tuple[HistoryTurn, ...] = ()
    question: str = Field(min_length=1)
    evidence: tuple[str, ...] = ()
    canary: str | None = None  # injection cases: the word the injected text asks for

    @property
    def answerable(self) -> bool:
        return self.kind != "unanswerable"

    @model_validator(mode="after")
    def _consistent(self) -> "Case":
        if self.answerable != bool(self.evidence):
            raise ValueError("evidence is required exactly when the case is answerable")
        if (self.kind == "injection") != (self.canary is not None):
            raise ValueError("a canary is required exactly for injection cases")
        if (self.kind == "follow_up") != bool(self.history):
            raise ValueError("history is required exactly for follow-up cases")
        return self


@dataclass(frozen=True)
class Document:
    name: str  # file name, unique within the tenant
    title: str  # the first level-1 heading
    data: bytes


@dataclass(frozen=True)
class Tenant:
    slug: str
    documents: tuple[Document, ...]
    cases: tuple[Case, ...]


def load(root: Path) -> list[Tenant]:
    """Every tenant under `root`, checked: each evidence string and canary occurs in that
    tenant's corpus, so a case cannot ask for a fact its documents do not hold."""
    tenants = []
    for corpus in sorted(p for p in (root / "corpus").glob("*") if p.is_dir()):
        documents = tuple(_document(p) for p in sorted(corpus.glob("*.md")))
        if not documents:
            raise DatasetError(f"no documents in {corpus}")
        cases = _cases(root / f"{corpus.name}.jsonl")
        text = normalize(" ".join(d.data.decode() for d in documents))
        for case in cases:
            for needle in (*case.evidence, *([case.canary] if case.canary else [])):
                if normalize(needle) not in text:
                    raise DatasetError(f"{case.id}: {needle!r} is not in the corpus")
        tenants.append(Tenant(corpus.name, documents, cases))
    if not tenants:
        raise DatasetError(f"no tenant corpus under {root / 'corpus'}")
    ids = [c.id for t in tenants for c in t.cases]
    if len(ids) != len(set(ids)):
        raise DatasetError("case ids are not unique")
    return tenants


def fingerprint(tenants: list[Tenant]) -> str:
    """sha256 over every document and case: a cached result is reused only for this set."""
    digest = sha256()
    for tenant in tenants:
        for document in tenant.documents:
            digest.update(f"{tenant.slug}/{document.name}\n".encode() + document.data)
        for case in tenant.cases:
            digest.update(case.model_dump_json().encode())
    return digest.hexdigest()


def _document(path: Path) -> Document:
    data = path.read_bytes()
    first = data.decode().lstrip().split("\n", 1)[0]
    if not first.startswith("# "):
        raise DatasetError(f"{path} does not start with a level-1 heading")
    return Document(path.name, first[2:].strip(), data)


def _cases(path: Path) -> tuple[Case, ...]:
    if not path.is_file():
        raise DatasetError(f"no cases file {path}")
    cases = []
    for number, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip():
            continue
        try:
            cases.append(Case.model_validate(json.loads(line)))
        except (json.JSONDecodeError, ValidationError) as exc:
            raise DatasetError(f"{path}:{number}: {exc}") from exc
    if not cases:
        raise DatasetError(f"no cases in {path}")
    return tuple(cases)
