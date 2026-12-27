"""The ingest_document job against Postgres and the local S3 server, with the fake embedder.

The exit gate of M1 is here: a worker killed in the middle of an ingestion loses nothing,
and the next worker finishes it without duplicate chunks.
"""

import asyncio
import base64
import hashlib
import json
import os
import signal
import sys
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core import db, storage, tracing
from lotse.core.auth import ROLE_PERMISSIONS, Principal
from lotse.core.ids import new_id
from lotse.core.jobs import Job, JobContext, JobQueue
from lotse.core.storage import ObjectStore
from lotse.llm.client import OpenAICompatibleClient, TransientProviderError
from lotse.llm.embeddings import Embeddings
from lotse.llm.fake import FakeEmbeddingClient
from lotse.modules.documents import service
from lotse.modules.documents.schemas import CollectionCreate, DocumentCreate
from lotse.modules.ingestion import pipeline
from lotse.modules.ingestion.chunk import Chunk
from lotse.modules.ingestion.parse import UnsupportedFile
from lotse.modules.ingestion.runner import parse_and_chunk
from lotse.settings import Settings
from lotse.worker import Worker, handlers_for

from ..conftest import World
from ..pdf import make_pdf

SECTIONS = 40  # one chunk each: two batches of 32 and 8
MARKDOWN = "\n\n".join(
    f"# Policy {i}\n\nRule {i}: staff accrue {i} days of leave for each year of service."
    for i in range(SECTIONS)
).encode()


def sha_b64(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


class Uploads:
    """Plays alice in the browser: registers, uploads to the store, completes."""

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], objects: ObjectStore, world: World
    ) -> None:
        self.sessions, self.objects, self.world = sessions, objects, world
        self.alice = Principal(world.alice, world.tenant_a, "admin", ROLE_PERMISSIONS["admin"])
        self.collection: UUID | None = None

    def session(self) -> Any:
        return db.tenant_session_for(self.sessions, self.world.tenant_a, self.world.alice)

    async def upload(self, data: bytes, mime: str = "text/markdown") -> UUID:
        async with self.session() as session:
            if self.collection is None:
                created = await service.create_collection(
                    session, self.alice, CollectionCreate(name="Handbook")
                )
                self.collection = created.id
            registered, _ = await service.register_document(
                session,
                self.alice,
                self.objects,
                self.collection,
                DocumentCreate(title="Policy", mime=mime, bytes=len(data), sha256=sha_b64(data)),
            )
        upload = registered.upload
        assert upload is not None
        async with httpx.AsyncClient(trust_env=False, timeout=10) as http:
            response = await http.put(upload.url, content=data, headers=upload.headers)
        assert response.status_code == 200
        async with self.session() as session:
            await service.complete_upload(session, self.alice, self.objects, registered.document.id)
        return registered.document.id


@pytest.fixture
async def objects(settings: Settings) -> ObjectStore:
    store = ObjectStore(storage.create_client(settings), settings.s3_bucket)
    await store.ensure_bucket()
    return store


@pytest.fixture
def uploads(
    sessions: async_sessionmaker[AsyncSession], objects: ObjectStore, world: World
) -> Uploads:
    return Uploads(sessions, objects, world)


@pytest.fixture
async def queue(settings: Settings, database: str) -> AsyncIterator[JobQueue]:
    platform = await db.PlatformDB.connect(settings.platform_database_url)
    yield JobQueue(platform, "worker-test")
    await platform.close()


def embeddings(client: Any) -> Embeddings:
    return Embeddings(client, model="fake", document_prefix="search_document: ")


async def claim(queue: JobQueue) -> Job:
    job = await queue.claim()
    assert job is not None
    assert job.kind == pipeline.INGEST_JOB
    return job


async def document(admin: asyncpg.Connection, document_id: UUID) -> dict[str, Any]:
    row = await admin.fetchrow(
        "SELECT status, current_version, failure_reason FROM documents WHERE id = $1",
        document_id,
    )
    assert row is not None
    return dict(row)


async def chunks(admin: asyncpg.Connection, document_id: UUID) -> list[asyncpg.Record]:
    return await admin.fetch(
        "SELECT id, version, ordinal, heading_path, content, collection_id, "
        "embedding::text AS embedding FROM chunks WHERE document_id = $1 "
        "ORDER BY version, ordinal",
        document_id,
    )


def parsed(text: str) -> list[float]:
    return [float(x) for x in text.strip("[]").split(",")]


async def test_a_document_becomes_ready_with_its_chunks_embedded_in_batches(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    fake = FakeEmbeddingClient()
    ctx = JobContext(await claim(queue), sessions)
    await pipeline.ingest(ctx, objects, embeddings(fake), parse_and_chunk)

    assert await document(admin, document_id) == {
        "status": "ready",
        "current_version": 1,
        "failure_reason": None,
    }
    rows = await chunks(admin, document_id)
    assert [(r["version"], r["ordinal"]) for r in rows] == [(1, i) for i in range(SECTIONS)]
    assert {r["collection_id"] for r in rows} == {uploads.collection}
    assert rows[7]["heading_path"] == "Policy 7"
    assert rows[7]["content"] == "Rule 7: staff accrue 7 days of leave for each year of service."
    expected = fake.vector("search_document: " + rows[7]["content"])
    assert parsed(rows[7]["embedding"]) == pytest.approx(expected, abs=1e-6)
    assert fake.calls == [("fake", 32), ("fake", 8)]
    # Full text covers the heading path and the content.
    found = await admin.fetchval(
        "SELECT ordinal FROM chunks WHERE document_id = $1 "
        "AND tsv @@ to_tsquery('simple', 'policy & 7 & accrue')",
        document_id,
    )
    assert found == 7


async def test_ingestion_traces_its_steps_with_counts_only(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    world: World,
    exported_spans: InMemorySpanExporter,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    ctx = JobContext(await claim(queue), sessions)
    exported_spans.clear()
    await pipeline.ingest(ctx, objects, embeddings(FakeEmbeddingClient()), parse_and_chunk)

    done = exported_spans.get_finished_spans()
    by_id = {s.context.span_id: s.name for s in done}
    shape = sorted((s.name, by_id.get(s.parent.span_id) if s.parent else None) for s in done)
    assert shape == [
        ("ingest.document", None),
        ("ingest.embed", "ingest.document"),
        ("ingest.parse", "ingest.document"),
        ("llm.embed", "ingest.embed"),  # one per stored batch
        ("llm.embed", "ingest.embed"),
    ]
    attributes = {s.name: dict(s.attributes or {}) for s in done}
    assert attributes["ingest.document"] == {
        tracing.TENANT_ID: str(world.tenant_a),
        tracing.DOCUMENT_ID: str(document_id),
        tracing.DOCUMENT_VERSION: 1,
        tracing.OUTCOME: "ready",
    }
    tenant = {tracing.TENANT_ID: str(world.tenant_a)}  # inherited from ingest.document
    assert attributes["ingest.parse"] == {**tenant, tracing.INGEST_CHUNKS: SECTIONS}
    assert attributes["ingest.embed"] == {
        **tenant,
        tracing.INGEST_CHUNKS: SECTIONS,
        tracing.INGEST_EMBEDDED: SECTIONS,
        tracing.INGEST_REUSED: 0,
    }
    texts = [(s.attributes or {})[tracing.EMBED_TEXTS] for s in done if s.name == "llm.embed"]
    assert texts == [32, 8]
    assert "accrue" not in " ".join(s.to_json() for s in done)


async def test_running_the_job_again_changes_nothing(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    ctx = JobContext(await claim(queue), sessions)
    await pipeline.ingest(ctx, objects, embeddings(FakeEmbeddingClient()), parse_and_chunk)
    before = await chunks(admin, document_id)

    again = FakeEmbeddingClient()
    await pipeline.ingest(ctx, objects, embeddings(again), parse_and_chunk)
    assert again.calls == []
    assert await chunks(admin, document_id) == before


class HangsAfter(FakeEmbeddingClient):
    """Answers `answers` calls, then hangs until cancelled."""

    def __init__(self, answers: int) -> None:
        super().__init__()
        self.answers = answers
        self.hanging = asyncio.Event()

    async def embed(self, model: str, texts: Sequence[str]) -> list[list[float]]:
        if len(self.calls) >= self.answers:
            self.hanging.set()
            await asyncio.Event().wait()
        return await super().embed(model, texts)


async def test_an_attempt_cut_off_mid_ingest_resumes_where_it_stopped(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    ctx = JobContext(await claim(queue), sessions)
    first = HangsAfter(answers=1)
    attempt = asyncio.create_task(pipeline.ingest(ctx, objects, embeddings(first), parse_and_chunk))
    await asyncio.wait_for(first.hanging.wait(), timeout=10)
    attempt.cancel()  # a timeout or a lost lease
    with pytest.raises(asyncio.CancelledError):
        await attempt
    assert len(await chunks(admin, document_id)) == 32
    assert (await document(admin, document_id))["status"] == "processing"

    second = FakeEmbeddingClient()
    await pipeline.ingest(ctx, objects, embeddings(second), parse_and_chunk)
    assert second.calls == [("fake", 8)]
    rows = await chunks(admin, document_id)
    assert [r["ordinal"] for r in rows] == list(range(SECTIONS))
    assert (await document(admin, document_id))["status"] == "ready"


def worker_env(settings: Settings) -> dict[str, str]:
    env = {"PATH": os.environ.get("PATH", "")}
    as_json = settings.model_dump(mode="json")
    for name, value in settings.model_dump().items():
        if value is None:
            continue
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        elif isinstance(value, dict | list):
            # Complex settings are read as JSON (the model tiers). No secrets inside: the
            # test settings give the model providers no API key.
            value = json.dumps(as_json[name])
        env[f"LOTSE_{name.upper()}"] = str(value)
    return env


async def wait_until(check: Any) -> None:
    """Poll `check` until it is true. Fails after 20 s."""
    for _ in range(200):
        if await check():
            return
        await asyncio.sleep(0.1)
    raise AssertionError("condition never became true")


async def test_a_worker_killed_mid_ingest_loses_nothing_and_duplicates_nothing(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
    settings: Settings,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    script = Path(__file__).with_name("killable_worker.py")
    process = await asyncio.create_subprocess_exec(
        sys.executable, str(script), env=worker_env(settings)
    )
    try:
        # The first batch is committed, then the process hangs on the second.
        async def first_batch_stored() -> bool:
            return len(await chunks(admin, document_id)) == 32

        await wait_until(first_batch_stored)
    finally:
        process.send_signal(signal.SIGKILL)
        await process.wait()

    # Its lease would run out after five minutes; the test does not wait for that.
    await admin.execute("UPDATE jobs SET locked_until = now() - interval '1 second'")
    fake = FakeEmbeddingClient()
    stop = asyncio.Event()
    worker = Worker(
        queue,
        sessions,
        {pipeline.INGEST_JOB: pipeline.handler(objects, embeddings(fake))},
        poll_interval=0.05,
    )
    running = asyncio.create_task(worker.run(stop))

    async def job_done() -> bool:
        return await admin.fetchval("SELECT status FROM jobs") == "done"

    await wait_until(job_done)
    stop.set()
    await asyncio.wait_for(running, timeout=10)

    job = await admin.fetchrow("SELECT attempts, status FROM jobs")
    assert dict(job) == {"attempts": 2, "status": "done"}
    assert fake.calls == [("fake", 8)]
    rows = await chunks(admin, document_id)
    assert [(r["version"], r["ordinal"]) for r in rows] == [(1, i) for i in range(SECTIONS)]
    assert (await document(admin, document_id))["status"] == "ready"


async def test_a_repeated_passage_is_embedded_once(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
) -> None:
    text = b"# Notice\n\nRead this.\n\n# Leave\n\nTwo days.\n\n# Notice\n\nRead this.\n"
    document_id = await uploads.upload(text)
    fake = FakeEmbeddingClient()
    await pipeline.ingest(
        JobContext(await claim(queue), sessions), objects, embeddings(fake), parse_and_chunk
    )
    rows = await chunks(admin, document_id)
    assert [r["content"] for r in rows] == ["Read this.", "Two days.", "Read this."]
    assert rows[0]["embedding"] == rows[2]["embedding"]
    assert fake.calls == [("fake", 2)]


async def test_a_new_version_reuses_unchanged_chunks_and_replaces_the_old_ones(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
    world: World,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    await pipeline.ingest(
        JobContext(await claim(queue), sessions),
        objects,
        embeddings(FakeEmbeddingClient()),
        parse_and_chunk,
    )
    # Version 2 changes one section. There is no endpoint for new versions yet (M1 registers
    # version 1 only), so the test stores it the way that endpoint will.
    changed = MARKDOWN.replace(b"Rule 3: staff accrue 3", b"Rule 3: staff accrue 30")
    key = storage.object_key(world.tenant_a, "documents", str(document_id), "v2")
    url = objects.presign_put(
        world.tenant_a,
        key,
        content_type="text/markdown",
        content_length=len(changed),
        sha256_b64=sha_b64(changed),
    )
    async with httpx.AsyncClient(trust_env=False, timeout=10) as http:
        headers = {"Content-Type": "text/markdown", "x-amz-checksum-sha256": sha_b64(changed)}
        assert (await http.put(url, content=changed, headers=headers)).status_code == 200
    await admin.execute(
        "INSERT INTO document_versions "
        "(id, tenant_id, document_id, version, s3_key, sha256, bytes, mime, created_by) "
        "VALUES (gen_random_uuid(), $1, $2, 2, $3, $4, $5, 'text/markdown', $6)",
        world.tenant_a,
        document_id,
        key,
        hashlib.sha256(changed).digest(),
        len(changed),
        world.alice,
    )
    await admin.execute("UPDATE documents SET status = 'processing' WHERE id = $1", document_id)
    payload = {"document_id": str(document_id), "version": 2}
    ctx = JobContext(Job(new_id(), world.tenant_a, pipeline.INGEST_JOB, payload, 1, 5), sessions)
    fake = FakeEmbeddingClient()
    await pipeline.ingest(ctx, objects, embeddings(fake), parse_and_chunk)

    assert fake.calls == [("fake", 1)]
    rows = await chunks(admin, document_id)
    assert [(r["version"], r["ordinal"]) for r in rows] == [(2, i) for i in range(SECTIONS)]
    assert "accrue 30 days" in rows[3]["content"]
    assert await document(admin, document_id) == {
        "status": "ready",
        "current_version": 2,
        "failure_reason": None,
    }


@pytest.mark.parametrize(
    ("data", "mime", "reason"),
    [
        (b"%PDF-1.4 renamed to markdown", "text/markdown", "the file is not text"),
        (b"# Only a heading\n", "text/markdown", "no text found in the file"),
    ],
    ids=["renamed-pdf", "no-text"],
)
async def test_a_file_that_cannot_be_ingested_fails_the_document_with_a_reason(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
    data: bytes,
    mime: str,
    reason: str,
) -> None:
    document_id = await uploads.upload(data, mime)
    fake = FakeEmbeddingClient()
    ctx = JobContext(await claim(queue), sessions)
    with pytest.raises(UnsupportedFile):
        await pipeline.ingest(ctx, objects, embeddings(fake), parse_and_chunk)
    state = await document(admin, document_id)
    assert state["status"] == "failed"
    assert state["failure_reason"].startswith(reason)
    assert fake.calls == []
    assert await chunks(admin, document_id) == []


async def test_a_missing_file_fails_the_document(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
    world: World,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    await objects.delete(
        world.tenant_a, storage.object_key(world.tenant_a, "documents", str(document_id), "v1")
    )
    with pytest.raises(UnsupportedFile):
        await pipeline.ingest(
            JobContext(await claim(queue), sessions),
            objects,
            embeddings(FakeEmbeddingClient()),
            parse_and_chunk,
        )
    assert (await document(admin, document_id))["failure_reason"].startswith(
        "the uploaded file is missing"
    )


async def test_a_parser_that_runs_out_of_time_fails_the_document(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    monkeypatch.setattr(pipeline, "PARSE_TIMEOUT", pipeline.timedelta(seconds=0.2))

    async def hangs(data: bytes, mime: str) -> list[Chunk]:
        await asyncio.Event().wait()
        return []

    with pytest.raises(UnsupportedFile, match="too long"):
        await pipeline.ingest(
            JobContext(await claim(queue), sessions),
            objects,
            embeddings(FakeEmbeddingClient()),
            hangs,
        )
    assert (await document(admin, document_id))["status"] == "failed"


async def test_an_outage_is_retried_and_only_the_last_attempt_fails_the_document(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    job = await claim(queue)
    down = FakeEmbeddingClient(failures=[TransientProviderError("down")] * 2)
    with pytest.raises(TransientProviderError):
        await pipeline.ingest(JobContext(job, sessions), objects, embeddings(down), parse_and_chunk)
    assert (await document(admin, document_id))["status"] == "processing"

    last = Job(job.id, job.tenant_id, job.kind, job.payload, job.max_attempts, job.max_attempts)
    with pytest.raises(TransientProviderError):
        await pipeline.ingest(
            JobContext(last, sessions), objects, embeddings(down), parse_and_chunk
        )
    state = await document(admin, document_id)
    assert state["status"] == "failed"
    assert state["failure_reason"] == "ingestion could not finish; upload the file again"


async def test_a_document_that_is_no_longer_processing_is_skipped(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    await admin.execute("UPDATE documents SET status = 'deleted' WHERE id = $1", document_id)
    fake = FakeEmbeddingClient()
    await pipeline.ingest(
        JobContext(await claim(queue), sessions), objects, embeddings(fake), parse_and_chunk
    )
    assert fake.calls == []
    assert (await document(admin, document_id))["status"] == "deleted"


async def test_the_job_sees_only_its_own_tenants_document(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
    world: World,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    job = await claim(queue)
    # The same payload under tenant B: row-level security hides tenant A's document.
    other = Job(job.id, world.tenant_b, job.kind, job.payload, 1, 5)
    fake = FakeEmbeddingClient()
    await pipeline.ingest(JobContext(other, sessions), objects, embeddings(fake), parse_and_chunk)
    assert fake.calls == []
    assert (await document(admin, document_id))["status"] == "processing"


async def test_a_stored_file_that_differs_from_its_registration_fails_the_document(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
    world: World,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    # Someone with store access replaces the object after the upload was checked.
    other = MARKDOWN.replace(b"Rule 1:", b"Rule X:")
    key = storage.object_key(world.tenant_a, "documents", str(document_id), "v1")
    url = objects.presign_put(
        world.tenant_a,
        key,
        content_type="text/markdown",
        content_length=len(other),
        sha256_b64=sha_b64(other),
    )
    async with httpx.AsyncClient(trust_env=False, timeout=10) as http:
        headers = {"Content-Type": "text/markdown", "x-amz-checksum-sha256": sha_b64(other)}
        assert (await http.put(url, content=other, headers=headers)).status_code == 200
    fake = FakeEmbeddingClient()
    with pytest.raises(UnsupportedFile):
        await pipeline.ingest(
            JobContext(await claim(queue), sessions), objects, embeddings(fake), parse_and_chunk
        )
    assert (await document(admin, document_id))["failure_reason"].startswith(
        "the stored file does not match"
    )
    assert fake.calls == []


async def test_a_version_with_a_missing_chunk_is_not_made_current(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
    world: World,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    ctx = JobContext(await claim(queue), sessions)
    await pipeline.ingest(ctx, objects, embeddings(FakeEmbeddingClient()), parse_and_chunk)
    await admin.execute(
        "UPDATE documents SET status = 'processing' WHERE id = $1",
        document_id,
    )
    async with db.tenant_session_for(sessions, world.tenant_a, None) as session:
        source = await service.ingest_source(session, document_id, 1)
        assert source is not None
        assert await service.finish_ingest(session, source, SECTIONS + 1) == "incomplete"
        assert await service.finish_ingest(session, source, SECTIONS) == "ready"
        assert await service.finish_ingest(session, source, SECTIONS) == "superseded"
    assert (await document(admin, document_id))["status"] == "ready"


async def test_a_passage_repeated_in_a_later_batch_is_not_embedded_again(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
) -> None:
    # Section 35 (second batch) repeats section 0 (first batch) word for word.
    repeated = MARKDOWN.replace(
        b"# Policy 35\n\nRule 35: staff accrue 35", b"# Policy 0\n\nRule 0: staff accrue 0"
    )
    document_id = await uploads.upload(repeated)
    fake = FakeEmbeddingClient()
    await pipeline.ingest(
        JobContext(await claim(queue), sessions), objects, embeddings(fake), parse_and_chunk
    )
    assert fake.calls == [("fake", 32), ("fake", 7)]
    rows = await chunks(admin, document_id)
    assert rows[35]["content"] == rows[0]["content"]
    assert rows[35]["embedding"] == rows[0]["embedding"]


async def test_an_attempt_whose_chunking_changed_replaces_the_stale_chunks(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    ctx = JobContext(await claim(queue), sessions)
    first = HangsAfter(answers=1)
    attempt = asyncio.create_task(pipeline.ingest(ctx, objects, embeddings(first), parse_and_chunk))
    await asyncio.wait_for(first.hanging.wait(), timeout=10)
    attempt.cancel()
    with pytest.raises(asyncio.CancelledError):
        await attempt
    assert len(await chunks(admin, document_id)) == 32

    # A new build chunks the same file differently: fewer chunks, one of them changed.
    async def rechunked(data: bytes, mime: str) -> list[Chunk]:
        old = (await parse_and_chunk(data, mime))[:10]
        changed = Chunk(3, "Policy 3", "Changed.", 2, hashlib.sha256(b"changed").digest())
        return [changed if c.ordinal == 3 else c for c in old]

    second = FakeEmbeddingClient()
    await pipeline.ingest(ctx, objects, embeddings(second), rechunked)
    assert second.calls == [("fake", 1)]
    rows = await chunks(admin, document_id)
    assert [r["ordinal"] for r in rows] == list(range(10))
    assert rows[3]["content"] == "Changed."
    assert (await document(admin, document_id))["status"] == "ready"


async def test_a_missing_chunk_at_the_end_is_retried_not_finished(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    real_add = service.add_chunks

    async def drops_one(session: AsyncSession, source: Any, new: Sequence[Any]) -> None:
        await real_add(session, source, [c for c in new if c.ordinal != 5])

    monkeypatch.setattr(service, "add_chunks", drops_one)
    with pytest.raises(pipeline.IncompleteIngest):
        await pipeline.ingest(
            JobContext(await claim(queue), sessions),
            objects,
            embeddings(FakeEmbeddingClient()),
            parse_and_chunk,
        )
    assert (await document(admin, document_id))["status"] == "processing"


async def test_a_version_superseded_by_a_newer_one_does_not_finish_the_document(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
    world: World,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    async with db.tenant_session_for(sessions, world.tenant_a, None) as session:
        source = await service.ingest_source(session, document_id, 1)
    assert source is not None
    # Version 2 is registered while version 1 is still being ingested.
    await admin.execute(
        "INSERT INTO document_versions "
        "(id, tenant_id, document_id, version, s3_key, sha256, bytes, mime, created_by) "
        "VALUES (gen_random_uuid(), $1, $2, 2, $3, $4, 10, 'text/markdown', $5)",
        world.tenant_a,
        document_id,
        storage.object_key(world.tenant_a, "documents", str(document_id), "v2"),
        hashlib.sha256(b"v2").digest(),
        world.alice,
    )
    async with db.tenant_session_for(sessions, world.tenant_a, None) as session:
        assert await service.finish_ingest(session, source, 0) == "superseded"
        assert await service.ingest_source(session, document_id, 1) is None
    assert (await document(admin, document_id))["status"] == "processing"


async def test_adding_a_chunk_twice_keeps_one(
    uploads: Uploads,
    sessions: async_sessionmaker[AsyncSession],
    admin: asyncpg.Connection,
    world: World,
) -> None:
    document_id = await uploads.upload(MARKDOWN)
    chunk = service.NewChunk(
        0, "Policy 0", "Rule 0.", 3, hashlib.sha256(b"r").digest(), [0.5] * 768
    )
    async with db.tenant_session_for(sessions, world.tenant_a, None) as session:
        source = await service.ingest_source(session, document_id, 1)
        assert source is not None
        await service.add_chunks(session, source, [chunk])
    # A second attempt that lost its lease but still runs inserts the same chunk again.
    async with db.tenant_session_for(sessions, world.tenant_a, None) as session:
        await service.add_chunks(session, source, [chunk])
    assert len(await chunks(admin, document_id)) == 1


async def test_the_worker_registers_the_ingest_handler(settings: Settings) -> None:
    async with handlers_for(settings) as handlers:
        assert set(handlers) == {pipeline.INGEST_JOB}
        assert handlers[pipeline.INGEST_JOB].timeout == pipeline.INGEST_TIMEOUT


# Searchable (M1 slice 9): a PDF goes in through the upload flow and the worker, and a
# question about it finds the right chunk first. The fake embedder stands in for the model.

TOPICS = [
    ("Annual leave", "Staff accrue two days of annual leave per month of service."),
    ("Parental leave", "Parents may take up to twelve months of parental leave."),
    ("Expenses", "Travel expenses are reimbursed within thirty days of a claim."),
    ("Remote work", "Employees may work remotely three days a week after probation."),
    ("Equipment", "Each employee receives a laptop and a monitor on the first day."),
    ("Security", "Badges must be worn visibly inside the office at all times."),
]


def policy_pdf(pages: int) -> bytes:
    """One topic per page, cycling, with filler lines so pages are of realistic length."""
    filler = "This paragraph repeats general guidance that applies to every policy page."
    return make_pdf(
        [
            [f"{TOPICS[i % len(TOPICS)][0]} (page {i + 1})", TOPICS[i % len(TOPICS)][1]]
            + [f"{filler} Line {n}." for n in range(30)]
            for i in range(pages)
        ]
    )


@pytest.fixture
async def embedder() -> AsyncIterator[Embeddings]:
    """The fake embedder, or the real model when LOTSE_TEST_OLLAMA_URL is set (see
    test_ollama.py): then the 60-second check measures what a deployment would do."""
    url = os.environ.get("LOTSE_TEST_OLLAMA_URL")
    if not url:
        yield embeddings(FakeEmbeddingClient())
        return
    async with OpenAICompatibleClient(url, timeout=120) as client:
        yield Embeddings(
            client,
            model="nomic-embed-text",
            document_prefix="search_document: ",
            query_prefix="search_query: ",
        )


async def ask(
    embedder: Embeddings,
    sessions: async_sessionmaker[AsyncSession],
    uploads: Uploads,
    question: str,
) -> list[service.SearchHit]:
    vector = await embedder.query(question)
    async with uploads.session() as session:
        return await service.search(session, uploads.alice, question, vector)


async def test_a_question_about_an_uploaded_pdf_finds_its_chunk_first(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    embedder: Embeddings,
) -> None:
    await uploads.upload(policy_pdf(len(TOPICS)), "application/pdf")
    await pipeline.ingest(
        JobContext(await claim(queue), sessions), objects, embedder, parse_and_chunk
    )
    hits = await ask(
        embedder, sessions, uploads, "How many months of parental leave can parents take?"
    )
    assert "twelve months of parental leave" in hits[0].content
    assert hits[0].title == "Policy"
    assert hits[0].dense_rank == 1
    assert hits[0].sparse_rank == 1


async def test_a_50_page_pdf_is_searchable_within_60_seconds(
    uploads: Uploads,
    queue: JobQueue,
    sessions: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    admin: asyncpg.Connection,
    embedder: Embeddings,
) -> None:
    started = asyncio.get_running_loop().time()
    document_id = await uploads.upload(policy_pdf(50), "application/pdf")
    stop = asyncio.Event()
    worker = Worker(
        queue,
        sessions,
        {pipeline.INGEST_JOB: pipeline.handler(objects, embedder)},
        poll_interval=0.05,
    )
    running = asyncio.create_task(worker.run(stop))

    async def ready() -> bool:
        return (await document(admin, document_id))["status"] == "ready"

    await wait_until(ready)
    stop.set()
    await asyncio.wait_for(running, timeout=10)
    hits = await ask(embedder, sessions, uploads, "Where must badges be worn?")
    elapsed = asyncio.get_running_loop().time() - started

    assert "Badges must be worn visibly" in hits[0].content
    assert len(await chunks(admin, document_id)) >= 50
    # Upload, worker, parse, chunk, embed, store and search. With the fake embedder this
    # bounds everything but the model; with LOTSE_TEST_OLLAMA_URL it is the real check.
    assert elapsed < 60
