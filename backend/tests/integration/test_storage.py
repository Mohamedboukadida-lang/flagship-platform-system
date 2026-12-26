"""Against the local S3 server (RustFS in compose and CI)."""

import base64
import hashlib
from collections.abc import AsyncIterator

import httpx
import pytest

from lotse.core import storage
from lotse.core.ids import new_id
from lotse.core.storage import KeyOutsideTenant, ObjectInfo, ObjectStore, ObjectTooLarge, object_key
from lotse.settings import Settings

BODY = b"%PDF-1.7 synthetic test document\n" * 100


def sha256_b64(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


@pytest.fixture
async def store(settings: Settings) -> ObjectStore:
    objects = ObjectStore(storage.create_client(settings), settings.s3_bucket)
    await objects.ensure_bucket()
    await objects.ensure_bucket()  # idempotent
    return objects


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
        yield client


async def upload(http: httpx.AsyncClient, url: str, body: bytes, sha: str) -> httpx.Response:
    headers = {"Content-Type": "application/pdf", "x-amz-checksum-sha256": sha}
    return await http.put(url, content=body, headers=headers)


async def test_presigned_upload_then_download_round_trips(
    store: ObjectStore, http: httpx.AsyncClient
) -> None:
    tenant = new_id()
    key = object_key(tenant, "documents", str(new_id()), "v1")
    sha = sha256_b64(BODY)
    put = store.presign_put(
        tenant, key, content_type="application/pdf", content_length=len(BODY), sha256_b64=sha
    )
    assert (await upload(http, put, BODY, sha)).status_code == 200

    assert await store.head(tenant, key) == ObjectInfo(size=len(BODY), sha256_b64=sha)
    got = await http.get(store.presign_get(tenant, key))
    assert got.status_code == 200
    assert got.content == BODY


async def test_store_rejects_a_body_that_does_not_match_the_signed_checksum(
    store: ObjectStore, http: httpx.AsyncClient
) -> None:
    tenant = new_id()
    key = object_key(tenant, "documents", str(new_id()), "v1")
    sha = sha256_b64(BODY)
    put = store.presign_put(
        tenant, key, content_type="application/pdf", content_length=len(BODY), sha256_b64=sha
    )
    tampered = b"X" + BODY[1:]
    assert (await upload(http, put, tampered, sha)).status_code == 400
    assert (await upload(http, put, tampered, sha256_b64(tampered))).status_code == 403
    assert await store.head(tenant, key) is None


async def test_a_signature_is_valid_for_its_own_key_only(
    store: ObjectStore, http: httpx.AsyncClient
) -> None:
    tenant = new_id()
    key = object_key(tenant, "documents", "a", "v1")
    sha = sha256_b64(BODY)
    put = store.presign_put(
        tenant, key, content_type="application/pdf", content_length=len(BODY), sha256_b64=sha
    )
    other = put.replace("/documents/a/", "/documents/b/")
    assert (await upload(http, other, BODY, sha)).status_code == 403


async def test_missing_object_and_idempotent_delete(
    store: ObjectStore, http: httpx.AsyncClient
) -> None:
    tenant = new_id()
    key = object_key(tenant, "documents", str(new_id()), "v1")
    assert await store.head(tenant, key) is None
    await store.delete(tenant, key)  # missing: no error

    sha = sha256_b64(BODY)
    put = store.presign_put(
        tenant, key, content_type="application/pdf", content_length=len(BODY), sha256_b64=sha
    )
    assert (await upload(http, put, BODY, sha)).status_code == 200
    await store.delete(tenant, key)
    assert await store.head(tenant, key) is None


async def test_get_reads_an_object_within_its_size_limit_only(
    store: ObjectStore, http: httpx.AsyncClient
) -> None:
    tenant = new_id()
    key = object_key(tenant, "documents", str(new_id()), "v1")
    sha = sha256_b64(BODY)
    put = store.presign_put(
        tenant, key, content_type="application/pdf", content_length=len(BODY), sha256_b64=sha
    )
    assert (await upload(http, put, BODY, sha)).status_code == 200

    assert await store.get(tenant, key, max_bytes=len(BODY)) == BODY
    with pytest.raises(ObjectTooLarge):
        await store.get(tenant, key, max_bytes=len(BODY) - 1)
    missing = object_key(tenant, "documents", str(new_id()), "v1")
    assert await store.get(tenant, missing, max_bytes=len(BODY)) is None
    with pytest.raises(KeyOutsideTenant):
        await store.get(new_id(), key, max_bytes=len(BODY))


async def preflight(
    http: httpx.AsyncClient, settings: Settings, origin: str, method: str = "PUT"
) -> int:
    response = await http.options(
        f"{settings.s3_endpoint_url}/{settings.s3_bucket}/tenants/{new_id()}/documents/x/v1",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": "content-type,x-amz-checksum-sha256",
        },
    )
    if response.status_code == 200:
        assert response.headers["access-control-allow-origin"] == origin
    return response.status_code


async def test_ensure_bucket_lets_the_console_upload_and_nobody_else(
    settings: Settings, http: httpx.AsyncClient
) -> None:
    store = ObjectStore(storage.create_client(settings), settings.s3_bucket)
    try:
        await store.ensure_bucket(cors_origin="http://console.test:5173")
        assert await preflight(http, settings, "http://console.test:5173") == 200
        assert await preflight(http, settings, "http://elsewhere.test") == 403
        assert await preflight(http, settings, "http://console.test:5173", "DELETE") == 403

        # Run again with another origin: the rule is replaced, not added to.
        await store.ensure_bucket(cors_origin="https://demo.test")
        assert await preflight(http, settings, "https://demo.test") == 200
        assert await preflight(http, settings, "http://console.test:5173") == 403
    finally:
        storage.create_client(settings).delete_bucket_cors(Bucket=settings.s3_bucket)
