"""Collections and the upload flow, end to end: API, Postgres and the local S3 server."""

import asyncio
import base64
import hashlib
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core import db, tracing
from lotse.core.auth import ROLE_PERMISSIONS, Principal
from lotse.core.storage import ObjectStore
from lotse.modules.documents import service

from ..conftest import FailingCommits, Jwks, World

BODY = b"%PDF-1.7 synthetic leave policy\n" * 50
# Same size, other bytes: only the checksum can tell them apart.
OTHER = BODY.replace(b"leave", b"LEAVE")


def sha(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


def auth(token: str, tenant: str = "tenant-a") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-Tenant": tenant}


@pytest.fixture
async def objects(app: FastAPI) -> ObjectStore:
    store: ObjectStore = app.state.resources.objects
    await store.ensure_bucket()
    return store


@pytest.fixture
async def s3() -> AsyncIterator[httpx.AsyncClient]:
    """Plays the browser: uploads straight to the store, never through the API."""
    async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
        yield client


class Api:
    def __init__(self, client: httpx.AsyncClient, jwks: Jwks) -> None:
        self.client, self.jwks = client, jwks

    async def call(
        self, method: str, path: str, sub: str = "sub-adam", tenant: str = "tenant-a", **kw: Any
    ) -> httpx.Response:
        return await self.client.request(
            method, path, headers=auth(self.jwks.token(sub), tenant), **kw
        )

    async def collection(self, name: str = "Handbook", sub: str = "sub-adam", **kw: Any) -> str:
        response = await self.call("POST", "/v1/collections", sub, json={"name": name, **kw})
        assert response.status_code == 201, response.text
        return str(response.json()["id"])

    async def register(
        self, collection: str, data: bytes = BODY, sub: str = "sub-adam", tenant: str = "tenant-a"
    ) -> httpx.Response:
        body = {"title": "Leave policy", "mime": "application/pdf", "bytes": len(data)}
        return await self.call(
            "POST",
            f"/v1/collections/{collection}/documents",
            sub,
            tenant,
            json={**body, "sha256": sha(data)},
        )

    async def complete(
        self, document: str, sub: str = "sub-adam", tenant: str = "tenant-a"
    ) -> httpx.Response:
        return await self.call("POST", f"/v1/documents/{document}/complete", sub, tenant)


@pytest.fixture
def api(client: httpx.AsyncClient, jwks: Jwks, world: World, objects: ObjectStore) -> Api:
    return Api(client, jwks)


async def put(s3: httpx.AsyncClient, upload: dict[str, Any], data: bytes = BODY) -> int:
    response = await s3.put(upload["url"], content=data, headers=upload["headers"])
    return response.status_code


async def jobs(admin: asyncpg.Connection) -> list[tuple[UUID, str, str]]:
    rows = await admin.fetch("SELECT tenant_id, kind, payload::text AS payload FROM jobs")
    return [(r["tenant_id"], r["kind"], r["payload"]) for r in rows]


async def test_upload_flow_registers_uploads_completes_and_queues_ingestion(
    api: Api, s3: httpx.AsyncClient, admin: asyncpg.Connection, world: World
) -> None:
    collection = await api.collection()
    listed = (await api.call("GET", "/v1/collections")).json()
    assert [c["id"] for c in listed["items"]] == [collection]

    registered = await api.register(collection)
    assert registered.status_code == 201, registered.text
    body = registered.json()
    document = body["document"]["id"]
    assert body["document"]["status"] == "pending"
    assert body["upload"]["method"] == "PUT"
    assert body["upload"]["headers"] == {
        "Content-Type": "application/pdf",
        "x-amz-checksum-sha256": sha(BODY),
    }
    assert await put(s3, body["upload"]) == 200

    completed = await api.complete(document)
    assert completed.status_code == 202, completed.text
    assert completed.json()["status"] == "processing"
    assert await jobs(admin) == [
        (world.tenant_a, "ingest_document", f'{{"version": 1, "document_id": "{document}"}}')
    ]


async def test_ingestion_is_queued_in_the_trace_of_the_completing_request(
    api: Api,
    s3: httpx.AsyncClient,
    admin: asyncpg.Connection,
    world: World,
    exported_spans: InMemorySpanExporter,
) -> None:
    collection = await api.collection()
    body = (await api.register(collection)).json()
    assert await put(s3, body["upload"]) == 200
    exported_spans.clear()
    assert (await api.complete(body["document"]["id"])).status_code == 202

    [request] = [s for s in exported_spans.get_finished_spans() if s.kind == SpanKind.SERVER]
    assert request.attributes is not None
    assert request.attributes[tracing.TENANT_ID] == str(world.tenant_a)
    traceparent = await admin.fetchval("SELECT traceparent FROM jobs")
    _, trace_id, _, _ = traceparent.split("-")
    assert trace_id == format(request.context.trace_id, "032x")


async def test_completing_twice_queues_one_ingestion(
    api: Api, s3: httpx.AsyncClient, admin: asyncpg.Connection
) -> None:
    body = (await api.register(await api.collection())).json()
    assert await put(s3, body["upload"]) == 200
    first = await api.complete(body["document"]["id"])
    second = await api.complete(body["document"]["id"])
    assert (first.status_code, second.status_code) == (202, 202)
    assert second.json()["status"] == "processing"
    assert len(await jobs(admin)) == 1


async def test_a_complete_racing_an_uncommitted_one_queues_nothing_more(
    api: Api,
    s3: httpx.AsyncClient,
    admin: asyncpg.Connection,
    objects: ObjectStore,
    sessions: async_sessionmaker[AsyncSession],
    world: World,
) -> None:
    body = (await api.register(await api.collection())).json()
    assert await put(s3, body["upload"]) == 200
    document = UUID(body["document"]["id"])
    adam = Principal(world.adam, world.tenant_a, "member", ROLE_PERMISSIONS["member"])

    async def complete() -> str:
        async with db.tenant_session_for(sessions, world.tenant_a, world.adam) as session:
            return (await service.complete_upload(session, adam, objects, document)).status

    async with db.tenant_session_for(sessions, world.tenant_a, world.adam) as first:
        await service.complete_upload(first, adam, objects, document)
        second = asyncio.create_task(complete())
        await asyncio.sleep(0.5)
        assert not second.done()  # waits for the first transaction's row lock
    assert await asyncio.wait_for(second, timeout=5) == "processing"
    assert len(await jobs(admin)) == 1


async def test_the_same_file_again_is_a_no_op_once_uploaded(
    api: Api, s3: httpx.AsyncClient, admin: asyncpg.Connection
) -> None:
    collection = await api.collection()
    body = (await api.register(collection)).json()
    assert await put(s3, body["upload"]) == 200
    assert (await api.complete(body["document"]["id"])).status_code == 202

    again = await api.register(collection)
    assert again.status_code == 200
    assert again.json()["document"]["id"] == body["document"]["id"]
    assert again.json()["upload"] is None
    assert await admin.fetchval("SELECT count(*) FROM documents") == 1


async def test_the_same_file_before_its_upload_gets_a_fresh_url_for_the_same_document(
    api: Api, s3: httpx.AsyncClient, admin: asyncpg.Connection
) -> None:
    collection = await api.collection()
    first = (await api.register(collection)).json()
    again = await api.register(collection)
    assert again.status_code == 200
    assert again.json()["document"]["id"] == first["document"]["id"]
    assert await put(s3, again.json()["upload"]) == 200
    assert (await api.complete(first["document"]["id"])).status_code == 202
    assert await admin.fetchval("SELECT count(*) FROM document_versions") == 1


async def test_a_changed_file_is_refused_deleted_and_not_ingested(
    api: Api, s3: httpx.AsyncClient, admin: asyncpg.Connection, objects: ObjectStore, world: World
) -> None:
    body = (await api.register(await api.collection())).json()
    document = body["document"]["id"]
    key = await admin.fetchval("SELECT s3_key FROM document_versions")
    # Another file under the same key, the way a second, unchecked writer would put it.
    url = objects.presign_put(
        world.tenant_a,
        key,
        content_type="application/pdf",
        content_length=len(OTHER),
        sha256_b64=sha(OTHER),
    )
    upload = {
        "url": url,
        "headers": {"Content-Type": "application/pdf", "x-amz-checksum-sha256": sha(OTHER)},
    }
    assert await put(s3, upload, OTHER) == 200

    response = await api.complete(document)
    assert response.status_code == 409
    assert "register it again" in response.json()["detail"]
    assert await objects.head(world.tenant_a, key) is None
    assert await jobs(admin) == []
    assert await admin.fetchval("SELECT status FROM documents") == "pending"


async def test_the_store_refuses_a_body_other_than_the_registered_one(
    api: Api, s3: httpx.AsyncClient
) -> None:
    body = (await api.register(await api.collection())).json()
    assert await put(s3, body["upload"], OTHER) != 200


async def test_completing_before_the_upload_is_a_conflict(
    api: Api, admin: asyncpg.Connection
) -> None:
    body = (await api.register(await api.collection())).json()
    response = await api.complete(body["document"]["id"])
    assert response.status_code == 409
    assert response.json()["detail"] == "the file has not been uploaded yet"
    assert await jobs(admin) == []


async def test_another_tenants_collection_and_document_are_404(
    api: Api, s3: httpx.AsyncClient, admin: asyncpg.Connection
) -> None:
    collection = await api.collection()
    body = (await api.register(collection)).json()
    assert await put(s3, body["upload"]) == 200

    assert (await api.register(collection, sub="sub-bob", tenant="tenant-b")).status_code == 404
    complete = await api.complete(body["document"]["id"], sub="sub-bob", tenant="tenant-b")
    assert complete.status_code == 404
    listed = (await api.call("GET", "/v1/collections", "sub-bob", "tenant-b")).json()
    assert listed["items"] == []
    assert await jobs(admin) == []


async def test_a_restricted_collection_is_invisible_without_a_grant(
    api: Api, admin: asyncpg.Connection, world: World
) -> None:
    restricted = await api.collection("Board minutes", sub="sub-alice", visibility="restricted")
    public = await api.collection("Handbook", sub="sub-alice")

    listed = (await api.call("GET", "/v1/collections")).json()
    assert [c["id"] for c in listed["items"]] == [public]
    assert (await api.register(restricted)).status_code == 404

    admin_view = (await api.call("GET", "/v1/collections", "sub-alice")).json()
    assert {c["id"] for c in admin_view["items"]} == {restricted, public}

    await admin.execute(
        "INSERT INTO collection_grants (tenant_id, collection_id, user_id, can_write) "
        "VALUES ($1, $2, $3, false)",
        world.tenant_a,
        UUID(restricted),
        world.adam,
    )
    listed = (await api.call("GET", "/v1/collections")).json()
    assert {c["id"] for c in listed["items"]} == {restricted, public}
    assert (await api.register(restricted)).status_code == 403


async def test_the_creator_of_a_restricted_collection_can_upload_to_it(api: Api) -> None:
    restricted = await api.collection("My notes", visibility="restricted")
    assert (await api.register(restricted)).status_code == 201


async def test_collection_names_are_unique_per_tenant(api: Api) -> None:
    await api.collection("Handbook")
    again = await api.call("POST", "/v1/collections", json={"name": "Handbook"})
    assert again.status_code == 409
    other_tenant = await api.call(
        "POST", "/v1/collections", "sub-bob", "tenant-b", json={"name": "Handbook"}
    )
    assert other_tenant.status_code == 201


async def test_collections_are_listed_in_pages(api: Api) -> None:
    created = [await api.collection(f"Collection {n}") for n in range(3)]
    first = (await api.call("GET", "/v1/collections", params={"limit": 2})).json()
    assert [c["id"] for c in first["items"]] == created[:2]
    assert first["next_cursor"] == created[1]
    second = (
        await api.call(
            "GET", "/v1/collections", params={"limit": 2, "cursor": first["next_cursor"]}
        )
    ).json()
    assert [c["id"] for c in second["items"]] == created[2:]
    assert second["next_cursor"] is None


# The documents page (M3): a collection's documents, newest first.


async def test_a_collections_documents_are_listed_newest_first_with_their_state(
    api: Api, admin: asyncpg.Connection
) -> None:
    collection = await api.collection()
    ids = [
        (await api.register(collection, data=BODY + bytes([n]))).json()["document"]["id"]
        for n in range(3)
    ]
    await admin.execute(
        "UPDATE documents SET status = 'failed', failure_reason = 'The PDF is encrypted.' "
        "WHERE id = $1",
        UUID(ids[0]),
    )
    await admin.execute("UPDATE documents SET status = 'deleted' WHERE id = $1", UUID(ids[1]))

    response = await api.call("GET", f"/v1/collections/{collection}/documents")
    assert response.status_code == 200, response.text
    body = response.json()
    assert [(d["id"], d["status"], d["failure_reason"]) for d in body["items"]] == [
        (ids[2], "pending", None),
        (ids[0], "failed", "The PDF is encrypted."),
    ]
    assert body["items"][0]["title"] == "Leave policy"
    assert body["items"][0]["current_version"] == 0  # none until an ingestion finishes
    assert body["next_cursor"] is None


async def test_a_collections_documents_are_listed_in_pages(api: Api) -> None:
    collection = await api.collection()
    ids = [
        (await api.register(collection, data=BODY + bytes([n]))).json()["document"]["id"]
        for n in range(3)
    ]
    path = f"/v1/collections/{collection}/documents"
    first = (await api.call("GET", path, params={"limit": 2})).json()
    assert [d["id"] for d in first["items"]] == [ids[2], ids[1]]
    assert first["next_cursor"] == ids[1]
    second = (
        await api.call("GET", path, params={"limit": 2, "cursor": first["next_cursor"]})
    ).json()
    assert [d["id"] for d in second["items"]] == [ids[0]]
    assert second["next_cursor"] is None
    assert (await api.call("GET", path, params={"cursor": "nope"})).status_code == 422


async def test_documents_of_a_collection_the_caller_cannot_see_are_404(api: Api) -> None:
    collection = await api.collection()
    await api.register(collection)
    restricted = await api.collection("Board minutes", sub="sub-alice", visibility="restricted")
    path = "/v1/collections/{}/documents"
    other = await api.call("GET", path.format(collection), "sub-bob", "tenant-b")
    hidden = await api.call("GET", path.format(restricted))
    unknown = await api.call("GET", path.format("00000000-0000-7000-8000-000000000000"))
    assert other.status_code == hidden.status_code == unknown.status_code == 404


# The citation popover (M3): the passage a citation points at.


async def stored_chunk(admin: asyncpg.Connection, document: str) -> str:
    """Marks the document ready at version 1 with one chunk, as an ingestion would."""
    row = await admin.fetchrow(
        "SELECT tenant_id, collection_id FROM documents WHERE id = $1", UUID(document)
    )
    chunk = UUID("01900000-0000-7000-8000-000000000001")
    await admin.execute(
        "UPDATE documents SET status = 'ready', current_version = 1 WHERE id = $1",
        UUID(document),
    )
    await admin.execute(
        "INSERT INTO chunks (id, tenant_id, document_id, collection_id, version, ordinal, "
        "heading_path, content, token_count, content_hash, embedding) "
        "VALUES ($1, $2, $3, $4, 1, 0, 'Leave > Accrual', "
        "'Staff accrue two days of leave per month.', 9, $5, $6::text::vector)",
        chunk,
        row["tenant_id"],
        UUID(document),
        row["collection_id"],
        hashlib.sha256(b"chunk").digest(),
        "[" + ",".join(["0.1"] * 768) + "]",
    )
    return str(chunk)


async def test_a_cited_passage_is_returned_with_its_place_in_the_document(
    api: Api, admin: asyncpg.Connection
) -> None:
    document = (await api.register(await api.collection())).json()["document"]["id"]
    chunk = await stored_chunk(admin, document)
    response = await api.call("GET", f"/v1/documents/{document}/chunks/{chunk}")
    assert response.status_code == 200, response.text
    assert response.json() == {
        "chunk_id": chunk,
        "document_id": document,
        "title": "Leave policy",
        "heading_path": "Leave > Accrual",
        "content": "Staff accrue two days of leave per month.",
        "version": 1,
        "current": True,
    }


async def test_a_passage_that_is_gone_or_hidden_is_404(api: Api, admin: asyncpg.Connection) -> None:
    document = (await api.register(await api.collection())).json()["document"]["id"]
    chunk = await stored_chunk(admin, document)
    path = f"/v1/documents/{document}/chunks/{chunk}"
    other = await api.call("GET", path, "sub-bob", "tenant-b")
    # Re-ingesting a document deletes the old version's chunks; the citation outlives them.
    await admin.execute("DELETE FROM chunks WHERE id = $1", UUID(chunk))
    gone = await api.call("GET", path)
    assert other.status_code == gone.status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"title": "x", "mime": "text/html", "bytes": 10, "sha256": sha(BODY)},
        {"title": "x", "mime": "application/pdf", "bytes": 26 * 1024 * 1024, "sha256": sha(BODY)},
        {"title": "x", "mime": "application/pdf", "bytes": 10, "sha256": "short"},
    ],
    ids=["type-not-accepted", "over-25-mb", "bad-sha"],
)
async def test_invalid_registrations_are_422(api: Api, body: dict[str, Any]) -> None:
    collection = await api.collection()
    response = await api.call("POST", f"/v1/collections/{collection}/documents", json=body)
    assert response.status_code == 422


# A failed commit is a 500, never a success: the session commits before the response.


async def test_a_collection_whose_commit_fails_is_not_reported_as_created(
    lenient_client: httpx.AsyncClient,
    jwks: Jwks,
    world: World,
    admin: asyncpg.Connection,
    failing: FailingCommits,
) -> None:
    await failing.on("collections")
    response = await Api(lenient_client, jwks).call(
        "POST", "/v1/collections", json={"name": "Handbook"}
    )
    assert response.status_code == 500
    assert await admin.fetchval("SELECT count(*) FROM collections") == 0


async def test_a_registration_whose_commit_fails_is_not_reported_as_created(
    lenient_client: httpx.AsyncClient,
    jwks: Jwks,
    api: Api,
    admin: asyncpg.Connection,
    failing: FailingCommits,
) -> None:
    collection = await api.collection()
    await failing.on("documents")
    response = await Api(lenient_client, jwks).register(collection)
    assert response.status_code == 500
    assert await admin.fetchval("SELECT count(*) FROM documents") == 0
    assert await admin.fetchval("SELECT count(*) FROM document_versions") == 0


async def test_a_complete_whose_commit_fails_queues_nothing_and_can_be_retried(
    lenient_client: httpx.AsyncClient,
    jwks: Jwks,
    api: Api,
    s3: httpx.AsyncClient,
    admin: asyncpg.Connection,
    failing: FailingCommits,
) -> None:
    body = (await api.register(await api.collection())).json()
    assert await put(s3, body["upload"]) == 200
    document = body["document"]["id"]
    await failing.on("documents")
    failed = await Api(lenient_client, jwks).complete(document)
    assert failed.status_code == 500
    assert await admin.fetchval("SELECT status FROM documents") == "pending"
    assert await jobs(admin) == []
    await failing.off("documents")
    retried = await api.complete(document)
    assert (retried.status_code, len(await jobs(admin))) == (202, 1)
