"""Runs the golden set through the same steps as a chat turn (modules/chat/service.py).

Documents go in through the real path: a collection, a registration, an upload to the object
store, completion, then the ingestion job, run here instead of by a worker. Each case then
goes through the rewrite (follow-ups only: without history it makes no call), retrieval in
one of four modes, the reranker (one mode only), and, when asked, the answer step. The judge
runs afterwards, as a step of its own. A result is written to the cache as soon as it
exists, so a stopped run resumes.
"""

import asyncio
import base64
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from hashlib import sha256
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from lotse.core.auth import ROLE_PERMISSIONS, Principal
from lotse.core.db import tenant_session_for
from lotse.core.errors import ValidationFailed
from lotse.core.ids import new_id
from lotse.core.jobs import JobContext, JobQueue
from lotse.core.storage import ObjectStore
from lotse.evals.dataset import Case, Tenant
from lotse.evals.judge import Claim, JudgeError, Source, judge
from lotse.llm.embeddings import Embeddings
from lotse.llm.gateway import CallContext, Gateway
from lotse.llm.ledger import LedgerEntry
from lotse.llm.prompts import Prompts
from lotse.llm.rerank import Reranker
from lotse.modules.documents import service as documents
from lotse.modules.documents.schemas import CollectionCreate, DocumentCreate, UploadOut
from lotse.modules.documents.service import SearchMode
from lotse.modules.ingestion import pipeline as ingestion
from lotse.modules.rag import service as rag

log = logging.getLogger(__name__)

Mode = Literal["keyword", "vector", "hybrid", "hybrid_rerank"]
MODES: tuple[Mode, ...] = ("keyword", "vector", "hybrid", "hybrid_rerank")
_SEARCH: dict[Mode, SearchMode] = {
    "keyword": "keyword",
    "vector": "vector",
    "hybrid": "hybrid",
    "hybrid_rerank": "hybrid",
}
MARKDOWN = "text/markdown"


class EvalError(Exception):
    """The run cannot go on: setup failed, or a mode needs something that is missing."""


@dataclass(frozen=True)
class RunConfig:
    """The settings a chat turn uses (core/settings.py), recorded with every result."""

    history_turns: int
    rewrite_seconds: float
    rerank_keep: int
    rerank_candidates: int
    rerank_seconds: float


@dataclass
class RecordingLedger:
    """Keeps the calls in memory: the runner reads each case's tokens and cost from it."""

    entries: list[LedgerEntry] = field(default_factory=list)

    async def record(self, entry: LedgerEntry) -> None:
        self.entries.append(entry)


Upload = Callable[[UploadOut, bytes], Awaitable[None]]


async def put_upload(upload: UploadOut, data: bytes) -> None:
    """PUT the file to its presigned URL, as the console does. The harness is a client of
    the API here, so it does not go through the application's storage module."""

    url = urlsplit(upload.url)
    connection_class = {"http": HTTPConnection, "https": HTTPSConnection}.get(url.scheme)
    if connection_class is None or not url.hostname:
        raise EvalError("the upload URL is not an HTTP URL")
    target = f"{url.path}?{url.query}" if url.query else url.path

    def put() -> int:
        connection = connection_class(url.hostname, url.port, timeout=60)
        try:
            connection.request(upload.method, target, body=data, headers=upload.headers)
            return int(connection.getresponse().status)
        finally:
            connection.close()

    status = await asyncio.to_thread(put)
    if status != 200:
        raise EvalError(f"upload answered {status}")


@dataclass
class Deps:
    sessions: async_sessionmaker[AsyncSession]
    jobs: JobQueue
    objects: ObjectStore
    embeddings: Embeddings
    gateway: Gateway
    ledger: RecordingLedger
    prompts: Prompts
    reranker: Reranker | None
    upload: Upload = put_upload


async def add_tenant(admin: AsyncEngine, slug: str) -> Principal:
    """A tenant and one admin in it. `admin` connects as the superuser, as the seed does:
    tenants and users are platform tables the application role cannot write."""
    tenant_id, user_id = new_id(), new_id()
    async with admin.begin() as connection:
        await connection.execute(
            text("INSERT INTO tenants (id, name, slug) VALUES (:id, :name, :slug)"),
            {"id": tenant_id, "name": f"Golden set {slug}", "slug": slug},
        )
        await connection.execute(
            text(
                "INSERT INTO users (id, oidc_sub, email, display_name) "
                "VALUES (:id, :sub, :email, :name)"
            ),
            {"id": user_id, "sub": f"eval-{slug}", "email": "", "name": "Evaluation"},
        )
        await connection.execute(
            text(
                "INSERT INTO memberships (tenant_id, user_id, role) "
                "VALUES (:tenant, :user, 'admin')"
            ),
            {"tenant": tenant_id, "user": user_id},
        )
    return Principal(user_id, tenant_id, "admin", ROLE_PERMISSIONS["admin"])


async def ingest(deps: Deps, principal: Principal, tenant: Tenant) -> int:
    """Upload and ingest every document of `tenant`. Returns the number of jobs run."""

    def session() -> Any:
        return tenant_session_for(deps.sessions, principal.tenant_id, principal.user_id)

    async with session() as s:
        collection = await documents.create_collection(
            s, principal, CollectionCreate(name="Golden set")
        )
    for document in tenant.documents:
        body = DocumentCreate(
            title=document.title,
            mime=MARKDOWN,
            bytes=len(document.data),
            sha256=base64.b64encode(sha256(document.data).digest()).decode(),
        )
        async with session() as s:
            registered, _ = await documents.register_document(
                s, principal, deps.objects, collection.id, body
            )
        if registered.upload is None:
            raise EvalError(f"{tenant.slug}/{document.name} was registered before")
        await deps.upload(registered.upload, document.data)
        async with session() as s:
            await documents.complete_upload(s, principal, deps.objects, registered.document.id)
    return await drain(deps)


async def drain(deps: Deps) -> int:
    """Run queued ingestion jobs until none is left. A failed job stops the run: a case
    scored against a corpus with a document missing would measure nothing."""
    spec = ingestion.handler(deps.objects, deps.embeddings)
    count = 0
    while (job := await deps.jobs.claim()) is not None:
        if job.kind != ingestion.INGEST_JOB:
            raise EvalError(f"unexpected job kind {job.kind}")
        try:
            await spec.run(JobContext(job, deps.sessions))
        except Exception as exc:
            await deps.jobs.fail(job, exc)
            raise EvalError(f"ingestion job {job.id} failed") from exc
        await deps.jobs.complete(job)
        count += 1
    return count


def _ms(start: float) -> int:
    return round((time.monotonic() - start) * 1000)


def _usage(entries: Sequence[LedgerEntry]) -> dict[str, Any]:
    return {
        "calls": len(entries),
        "input_tokens": sum(e.input_tokens for e in entries),
        "output_tokens": sum(e.output_tokens for e in entries),
        "cost_usd": str(sum((e.cost_usd for e in entries), Decimal(0))),
    }


_WARM_UP_SECONDS = 300.0


async def warm_up(deps: Deps, principal: Principal, case: Case) -> None:
    """One rewrite with a generous budget, its result thrown away, so that the timed rewrites
    find the model loaded. Without it the first ones time out while the model loads, and
    the run measures the machine (docs/what-broke.md, 2026-12-25)."""
    ctx = CallContext(tenant_id=principal.tenant_id, user_id=principal.user_id)
    await rag.rewrite(
        deps.gateway,
        deps.prompts,
        ctx,
        case.question,
        [rag.Turn(turn.role, turn.content) for turn in case.history],
        turns=max(len(case.history), 1),
        budget_seconds=_WARM_UP_SECONDS,
    )


async def rewrite_case(
    deps: Deps, config: RunConfig, principal: Principal, case: Case
) -> dict[str, Any]:
    """The standalone query for `case`, as JSON. Made once per case, before any mode runs:
    it does not depend on the mode, and making them all together keeps the small model
    loaded (one machine cannot hold every model at once, and a reload would blow the
    rewrite's time budget and measure the machine instead of the pipeline)."""
    ctx = CallContext(tenant_id=principal.tenant_id, user_id=principal.user_id)
    first_entry = len(deps.ledger.entries)
    started = time.monotonic()
    rewritten = await rag.rewrite(
        deps.gateway,
        deps.prompts,
        ctx,
        case.question,
        [rag.Turn(turn.role, turn.content) for turn in case.history],
        turns=config.history_turns,
        budget_seconds=config.rewrite_seconds,
    )
    return {
        "query": rewritten.query,
        "fallback": rewritten.fallback,
        "ms": _ms(started),
        "usage": _usage(deps.ledger.entries[first_entry:]),
    }


async def run_case(
    deps: Deps,
    config: RunConfig,
    principal: Principal,
    case: Case,
    mode: Mode,
    rewritten: dict[str, Any],
    *,
    generate: bool,
) -> dict[str, Any]:
    """One case in one mode, from its rewrite, as a JSON-ready record of what happened."""
    if mode == "hybrid_rerank" and deps.reranker is None:
        raise EvalError("hybrid_rerank needs a reranker (LOTSE_RERANK_MODEL_DIR)")
    ctx = CallContext(tenant_id=principal.tenant_id, user_id=principal.user_id)
    first_entry = len(deps.ledger.entries)
    query: str = rewritten["query"]
    ms: dict[str, int] = {"rewrite": rewritten["ms"]}

    started = time.monotonic()
    async with tenant_session_for(deps.sessions, principal.tenant_id, principal.user_id) as s:
        hits = await rag.retrieve(s, principal, deps.embeddings, query, mode=_SEARCH[mode])
    ms["retrieve"] = _ms(started)

    started = time.monotonic()
    reranked = await rag.rerank(
        deps.reranker if mode == "hybrid_rerank" else None,
        query,
        hits,
        keep=config.rerank_keep,
        candidates=config.rerank_candidates,
        budget_seconds=config.rerank_seconds,
    )
    ms["rerank"] = _ms(started)

    record: dict[str, Any] = {
        "case": case.id,
        "mode": mode,
        "query": query,
        "rewrite_fallback": rewritten["fallback"],
        "rewrite_usage": rewritten["usage"],
        "rerank_fallback": None if mode != "hybrid_rerank" else reranked.fallback,
        "candidates": len(hits),
        "sources": [
            {
                "chunk": str(r.hit.chunk_id),
                "title": r.hit.title,
                "heading": r.hit.heading_path,
                "content": r.hit.content,
                "rerank_score": r.rerank_score,
            }
            for r in reranked.hits
        ],
        "generated": generate,
        "ms": ms,
    }
    if not generate:
        record["usage"] = _usage(deps.ledger.entries[first_entry:])
        return record

    started = time.monotonic()
    try:
        # The standalone query, as the chat turn passes it. No threshold: abstention on a
        # low score is calibrated from these runs, not applied in them.
        answer = await rag.answer(deps.gateway, deps.prompts, ctx, query, reranked, threshold=None)
    except ValidationFailed:
        record["answer"] = {"error": "invalid_output"}
        answer = None
    ms["answer"] = _ms(started)
    record["usage"] = _usage(deps.ledger.entries[first_entry:])

    if answer is not None:
        record["answer"] = {
            "error": None,
            "abstained": answer.abstained,
            "dropped": answer.dropped,
            "repaired": answer.repaired,
            "sentences": [
                {"text": s.text, "sources": [str(h.chunk_id) for h in s.sources]}
                for s in answer.sentences
            ],
        }
    return record


def judgeable(record: Mapping[str, Any]) -> bool:
    """Whether the record holds sentences to judge."""
    answer = record.get("answer")
    return bool(answer and answer["error"] is None and answer["sentences"])


async def judge_record(
    deps: Deps, principal: Principal, record: Mapping[str, Any]
) -> dict[str, Any]:
    """The judge's verdicts on a record's sentences, as JSON. A separate step, cached on its
    own: changing the judge prompt re-judges the answers without making them again."""
    sources = {s["chunk"]: Source(s["chunk"], s["content"]) for s in record["sources"]}
    claims = [
        # A citation of a chunk that was not shown has no text to judge against.
        Claim(s["text"], tuple(sources[c] for c in s["sources"] if c in sources))
        for s in record["answer"]["sentences"]
    ]
    ctx = CallContext(tenant_id=principal.tenant_id, user_id=principal.user_id)
    first_entry = len(deps.ledger.entries)
    started = time.monotonic()
    try:
        faithful: list[bool] | None = await judge(deps.gateway, deps.prompts, ctx, claims)
        error = False
    except JudgeError:
        faithful, error = None, True
    return {
        "faithful": faithful,
        "judge_error": error,
        "ms": _ms(started),
        "usage": _usage(deps.ledger.entries[first_entry:]),
    }


def cache_key(**parts: Any) -> str:
    """sha256 of everything a result depends on, so a change of any of it reruns the case."""
    return sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def rewrite_key(depends_on: Mapping[str, Any], rewrite_prompt: str, case: Case) -> str:
    """The key of a case's rewrite: its own inputs only, not the answer prompt, the search or
    the reranker, so that changing those reuses the rewrites and compares like with like."""
    config: RunConfig = depends_on["config"]
    return cache_key(
        dataset=depends_on["dataset"],
        history_turns=config.history_turns,
        rewrite_seconds=config.rewrite_seconds,
        tiers=depends_on["tiers"],
        prompt=rewrite_prompt,
        case=case.model_dump(),
        step="rewrite",
    )


def record_key(
    depends_on: Mapping[str, Any],
    case: Case,
    mode: Mode,
    rewrite: Mapping[str, Any],
    *,
    generate: bool,
) -> str:
    """The key of a case's record in one mode. It names the rewrite the record was made
    from: a record made from another rewrite is another result."""
    return cache_key(
        **depends_on,
        case=case.model_dump(),
        mode=mode,
        generate=generate,
        rewrite=[rewrite["query"], rewrite["fallback"]],
    )


class Cache:
    """One JSON file per result. Writes go through a temporary file, so a run killed while
    writing leaves no half-written result behind."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    def get(self, key: str) -> dict[str, Any] | None:
        path = self.root / f"{key}.json"
        if not path.is_file():
            return None
        value: dict[str, Any] = json.loads(path.read_text())
        return value

    def put(self, key: str, record: dict[str, Any]) -> None:
        temporary = self.root / f"{key}.tmp"
        temporary.write_text(json.dumps(record, indent=1))
        temporary.replace(self.root / f"{key}.json")
