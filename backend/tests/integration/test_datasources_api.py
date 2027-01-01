"""Connecting a data source (M5 slice 3): the checks, the address guard, tenancy, secrecy.

The tenant database is the demo shop, built by `lotse.shop` in a throwaway
`lotse_shop_ds_test` with test-only roles, dropped afterwards. Its Postgres listens on
127.0.0.1, which the address guard refuses unless the settings allow it: these tests allow
it, except where they test the refusal.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from lotse import shop
from lotse.core import external_db
from lotse.core.crypto import SqlKeyStore
from lotse.core.db import tenant_session_for
from lotse.core.resources import Resources
from lotse.main import create_app
from lotse.settings import Settings

from ..conftest import ADMIN_PASSWORD, PG_HOST, Jwks, World, dsn, make_settings

DATABASE = "lotse_shop_ds_test"
PASSWORD = "reader_ds_test_pw"
WRONG_PASSWORD = "wrong_ds_test_pw"
READER = "lotse_test_reader_ds"
WRITER = "lotse_test_writer_ds"  # a reader that was also granted INSERT on a table
LAX = "lotse_test_lax_ds"  # a reader whose read-only default was reset
BLIND = "lotse_test_blind_ds"  # may log in and sees nothing
ROLES = [READER, WRITER, LAX, BLIND]
HOST, PORT = PG_HOST.split(":")
ADMIN_URL = dsn("postgres", ADMIN_PASSWORD, "postgres", "postgresql+asyncpg")
ALLOW_LOOPBACK = ["127.0.0.1/32"]


async def _drop() -> None:
    conn = await asyncpg.connect(dsn("postgres", ADMIN_PASSWORD, "postgres"))
    try:
        await conn.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
        for role in ROLES:
            await conn.execute(f"DROP ROLE IF EXISTS {role}")
    finally:
        await conn.close()


async def _build() -> None:
    readers = {READER: shop.ALL_VIEWS, WRITER: shop.ALL_VIEWS, LAX: shop.ALL_VIEWS}
    await shop.build(ADMIN_URL, database=DATABASE, readers=readers, reader_password=PASSWORD)
    conn = await asyncpg.connect(dsn("postgres", ADMIN_PASSWORD, DATABASE))
    try:
        await conn.execute(f"GRANT INSERT ON shop.orders TO {WRITER}")
        await conn.execute(f"ALTER ROLE {LAX} RESET default_transaction_read_only")
        await conn.execute(f"CREATE ROLE {BLIND} LOGIN PASSWORD '{PASSWORD}'")
        await conn.execute(f"ALTER ROLE {BLIND} SET default_transaction_read_only = on")
        await conn.execute(f"GRANT CONNECT ON DATABASE {DATABASE} TO {BLIND}")
    finally:
        await conn.close()


@pytest.fixture(scope="module")
def tenant_db() -> Iterator[None]:
    asyncio.run(_drop())
    asyncio.run(_build())
    yield
    asyncio.run(_drop())


@pytest.fixture
def settings(jwks: Jwks) -> Settings:
    return make_settings(jwks, datasource_allowed_networks=ALLOW_LOOPBACK)


@asynccontextmanager
async def other_app(settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            yield http


def auth(jwks: Jwks, sub: str = "sub-alice", tenant: str = "tenant-a") -> dict[str, str]:
    return {"Authorization": f"Bearer {jwks.token(sub)}", "X-Tenant": tenant}


_keys = iter(range(10**6))


def new_key() -> str:
    return f"test-key-{next(_keys):08d}"


def source(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": "Shop",
        "host": HOST,
        "port": int(PORT),
        "database": DATABASE,
        "user": READER,
        "password": PASSWORD,
        "tls": "disable",  # the local Postgres has no TLS
    }
    body.update(overrides)
    return body


async def post(
    client: httpx.AsyncClient,
    jwks: Jwks,
    body: dict[str, Any],
    *,
    key: str | None = None,
    sub: str = "sub-alice",
    tenant: str = "tenant-a",
) -> httpx.Response:
    headers = {**auth(jwks, sub, tenant), "Idempotency-Key": key or new_key()}
    return await client.post("/v1/data-sources", json=body, headers=headers)


def resources(app: FastAPI) -> Resources:
    found: Resources = app.state.resources
    return found


async def stored_rows(admin: asyncpg.Connection) -> list[asyncpg.Record]:
    rows: list[asyncpg.Record] = await admin.fetch("SELECT * FROM data_sources")
    return rows


async def audit_rows(admin: asyncpg.Connection) -> list[asyncpg.Record]:
    rows: list[asyncpg.Record] = await admin.fetch("SELECT * FROM audit_log ORDER BY at, id")
    return rows


def refusal(response: httpx.Response) -> tuple[str, str | None]:
    assert response.status_code == 422, response.text
    problem = response.json()
    assert problem["code"] == "data_source_refused"
    return problem["reason"], problem.get("check")


pytestmark = pytest.mark.usefixtures("tenant_db")


# --- The reader connects ----------------------------------------------------------------


async def test_the_reader_connects_and_sees_the_views(
    client: httpx.AsyncClient, jwks: Jwks, world: World, admin: asyncpg.Connection
) -> None:
    response = await post(client, jwks, source())
    assert response.status_code == 201, response.text
    out = response.json()
    assert out["name"] == "Shop"
    assert out["status"] == "active"
    assert out["table_count"] == 4
    tables = {(t["schema"], t["name"]): t for t in out["tables"]}
    assert set(tables) == {
        ("reporting", "customers"),
        ("reporting", "products"),
        ("reporting", "orders"),
        ("reporting", "order_items"),
    }
    assert {t["kind"] for t in out["tables"]} == {"view"}
    customers = [c["name"] for c in tables[("reporting", "customers")]["columns"]]
    assert "email" not in customers
    assert customers[0] == "id"
    # Where the source is and how it logs in is never shown.
    assert not {"host", "port", "database", "user", "password", "tls"} & set(out)

    listed = await client.get("/v1/data-sources", headers=auth(jwks))
    assert [s["id"] for s in listed.json()["items"]] == [out["id"]]
    assert "tables" not in listed.json()["items"][0]
    one = await client.get(f"/v1/data-sources/{out['id']}", headers=auth(jwks))
    assert one.json() == out


async def test_the_stored_target_is_ciphertext_that_decrypts_to_the_target(
    client: httpx.AsyncClient, app: FastAPI, jwks: Jwks, world: World, admin: asyncpg.Connection
) -> None:
    created = (await post(client, jwks, source())).json()
    [row] = await stored_rows(admin)
    assert PASSWORD.encode() not in row["dsn_ciphertext"]
    assert READER.encode() not in row["dsn_ciphertext"]
    keyring = resources(app).keyring
    assert keyring is not None
    async with tenant_session_for(resources(app).session_factory, world.tenant_a, None) as s:
        plain = await keyring.decrypt(
            SqlKeyStore(s), world.tenant_a, "data_source_dsn", row["dsn_ciphertext"]
        )
    target = external_db.Target.from_bytes(plain)
    assert (target.user, target.password, target.database) == (READER, PASSWORD, DATABASE)
    assert str(row["id"]) == created["id"]
    assert row["created_by"] == world.alice


async def test_connecting_is_audited(
    client: httpx.AsyncClient, jwks: Jwks, world: World, admin: asyncpg.Connection
) -> None:
    created = (await post(client, jwks, source())).json()
    [row] = await audit_rows(admin)
    assert row["tenant_id"] == world.tenant_a
    assert row["actor_id"] == world.alice
    assert row["action"] == "datasource.connect"
    assert (row["target_type"], row["target_id"]) == ("data_source", created["id"])
    assert json.loads(row["detail"]) == {"name": "Shop", "tables": 4}
    assert str(row["ip"]) == "127.0.0.1"
    assert row["trace_id"] is not None
    assert len(row["trace_id"]) == 32


# --- Roles that could write, or see nothing ----------------------------------------------


@pytest.mark.parametrize(
    ("user", "password", "check"),
    [
        (WRITER, PASSWORD, "write_privileges"),
        (LAX, PASSWORD, "read_only_default"),
        ("postgres", ADMIN_PASSWORD, "role_attributes"),
    ],
    ids=["insert grant", "no read-only default", "superuser"],
)
async def test_a_role_that_can_write_is_refused(
    client: httpx.AsyncClient,
    jwks: Jwks,
    world: World,
    admin: asyncpg.Connection,
    user: str,
    password: str,
    check: str,
) -> None:
    response = await post(client, jwks, source(user=user, password=password))
    assert refusal(response) == ("can_write", check)
    assert await stored_rows(admin) == []
    assert await audit_rows(admin) == []


async def test_a_role_that_sees_nothing_is_refused(
    client: httpx.AsyncClient, jwks: Jwks, world: World
) -> None:
    response = await post(client, jwks, source(user=BLIND))
    assert refusal(response) == ("nothing_visible", None)


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"password": WRONG_PASSWORD}, "login_failed"),
        ({"database": "lotse_no_such_db"}, "login_failed"),
        ({"port": 1}, "unreachable"),
    ],
    ids=["wrong password", "no such database", "nothing listening"],
)
async def test_a_failed_login_is_refused_with_its_reason(
    client: httpx.AsyncClient,
    jwks: Jwks,
    world: World,
    overrides: dict[str, Any],
    reason: str,
) -> None:
    assert refusal(await post(client, jwks, source(**overrides))) == (reason, None)


# --- The address guard ------------------------------------------------------------------


async def test_a_private_address_is_refused_without_the_setting(
    jwks: Jwks, world: World, admin: asyncpg.Connection
) -> None:
    async with other_app(make_settings(jwks)) as strict:
        for host in (HOST, "localhost"):
            response = await post(strict, jwks, source(host=host))
            assert refusal(response) == ("address_not_allowed", None), host
    assert await stored_rows(admin) == []


async def test_the_metadata_address_is_refused_even_with_the_setting(
    client: httpx.AsyncClient, jwks: Jwks, world: World
) -> None:
    response = await post(client, jwks, source(host="169.254.169.254"))
    assert refusal(response) == ("address_not_allowed", None)


async def test_a_name_that_resolves_to_a_refused_address_is_refused(
    client: httpx.AsyncClient, jwks: Jwks, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked_up: list[str] = []

    async def private(host: str, port: int) -> list[str]:
        looked_up.append(host)
        return ["10.0.0.5"]

    monkeypatch.setattr(external_db, "_getaddrinfo", private)
    response = await post(client, jwks, source(host="db.example.test"))
    assert refusal(response) == ("address_not_allowed", None)
    assert looked_up == ["db.example.test"]


# --- Tenancy and permissions ------------------------------------------------------------


async def test_a_member_may_not_manage_data_sources(
    client: httpx.AsyncClient, jwks: Jwks, world: World, admin: asyncpg.Connection
) -> None:
    created = (await post(client, jwks, source())).json()
    member = auth(jwks, "sub-adam")
    assert (await post(client, jwks, source(name="Other"), sub="sub-adam")).status_code == 403
    assert (await client.get("/v1/data-sources", headers=member)).status_code == 403
    one = f"/v1/data-sources/{created['id']}"
    assert (await client.get(one, headers=member)).status_code == 403
    assert (await client.delete(one, headers=member)).status_code == 403
    script = "/v1/data-sources/role-script?role=r&database=d&view=s.v"
    assert (await client.get(script, headers=member)).status_code == 403
    assert len(await stored_rows(admin)) == 1


async def test_another_tenants_source_is_not_found(
    client: httpx.AsyncClient, jwks: Jwks, world: World, admin: asyncpg.Connection
) -> None:
    created = (await post(client, jwks, source())).json()
    bob = auth(jwks, "sub-bob", "tenant-b")
    one = f"/v1/data-sources/{created['id']}"
    assert (await client.get(one, headers=bob)).status_code == 404
    assert (await client.delete(one, headers=bob)).status_code == 404
    assert (await client.get("/v1/data-sources", headers=bob)).json()["items"] == []
    assert len(await stored_rows(admin)) == 1


# --- Secrecy ----------------------------------------------------------------------------


def _texts(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _texts(v)
    elif isinstance(value, list | tuple):
        for v in value:
            yield from _texts(v)
    else:
        yield repr(value)


async def test_the_password_appears_in_no_response_log_record_span_or_redis_value(
    client: httpx.AsyncClient,
    app: FastAPI,
    jwks: Jwks,
    world: World,
    caplog: pytest.LogCaptureFixture,
    exported_spans: InMemorySpanExporter,
) -> None:
    caplog.set_level(logging.DEBUG)
    responses = [
        await post(client, jwks, source()),
        await post(client, jwks, source(name="Wrong", password=WRONG_PASSWORD)),
        await post(client, jwks, source(name="Writer", user=WRITER)),
    ]
    assert [r.status_code for r in responses] == [201, 422, 422]
    created = responses[0].json()["id"]
    responses.append(await client.get(f"/v1/data-sources/{created}", headers=auth(jwks)))
    responses.append(await client.get("/v1/data-sources", headers=auth(jwks)))

    texts: list[str] = []
    for response in responses:
        texts += [response.text, *(f"{k}: {v}" for k, v in response.headers.items())]
    assert caplog.records, "nothing was logged, so nothing was checked"
    for record in caplog.records:
        texts += [record.getMessage(), *_texts(vars(record))]
    spans = exported_spans.get_finished_spans()
    assert spans, "no span was recorded, so none was checked"
    for span in spans:
        texts += [span.name, *_texts(dict(span.attributes or {}))]
        for event in span.events:
            texts += [event.name, *_texts(dict(event.attributes or {}))]
    redis = resources(app).redis
    for name in await redis.keys("idem:*"):
        texts.append((await redis.get(name) or b"").decode())

    for secret in (PASSWORD, WRONG_PASSWORD):
        leaks = [t for t in texts if secret in t]
        assert leaks == [], f"{secret} leaked"


# --- Idempotency, names, deletion -------------------------------------------------------


async def test_a_replay_returns_the_first_source(
    client: httpx.AsyncClient, jwks: Jwks, world: World, admin: asyncpg.Connection
) -> None:
    first = await post(client, jwks, source(), key="replayed-key-1")
    again = await post(client, jwks, source(), key="replayed-key-1")
    assert again.status_code == 201
    assert again.json() == first.json()
    assert len(await stored_rows(admin)) == 1
    assert len(await audit_rows(admin)) == 1
    # The password is not part of the request's hash (it never reaches Redis): with
    # another password the request is the same one, and the first source answers.
    repassword = await post(client, jwks, source(password=WRONG_PASSWORD), key="replayed-key-1")
    assert repassword.json() == first.json()
    other = await post(client, jwks, source(name="Else"), key="replayed-key-1")
    assert other.status_code == 409


async def test_a_taken_name_is_a_conflict(
    client: httpx.AsyncClient, jwks: Jwks, world: World, admin: asyncpg.Connection
) -> None:
    assert (await post(client, jwks, source())).status_code == 201
    assert (await post(client, jwks, source())).status_code == 409
    # The same name in another tenant is another source.
    assert (await post(client, jwks, source(), sub="sub-bob", tenant="tenant-b")).status_code == 201
    assert len(await stored_rows(admin)) == 2


async def test_deleting_a_source_removes_it_audits_it_and_closes_its_pool(
    client: httpx.AsyncClient, app: FastAPI, jwks: Jwks, world: World, admin: asyncpg.Connection
) -> None:
    created = (await post(client, jwks, source())).json()
    source_id = UUID(created["id"])
    pools = resources(app).external_pools

    async def load() -> external_db.Target:
        return external_db.Target(HOST, int(PORT), DATABASE, READER, PASSWORD, "disable")

    pool = await pools.get((world.tenant_a, source_id), load)
    async with pool.acquire() as conn:
        assert await conn.fetchrow("SELECT count(*) AS n FROM products") == {"n": 20}

    one = f"/v1/data-sources/{created['id']}"
    assert (await client.delete(one, headers=auth(jwks))).status_code == 204
    assert pool.is_closed()
    assert len(pools) == 0
    assert (await client.get(one, headers=auth(jwks))).status_code == 404
    assert (await client.delete(one, headers=auth(jwks))).status_code == 404
    assert await stored_rows(admin) == []
    actions = [(r["action"], r["target_id"], r["actor_id"]) for r in await audit_rows(admin)]
    assert actions == [
        ("datasource.connect", created["id"], world.alice),
        ("datasource.delete", created["id"], world.alice),
    ]


# --- The role script and the missing key ------------------------------------------------


async def test_the_role_script_is_shown_for_the_views_asked(
    client: httpx.AsyncClient, jwks: Jwks, world: World
) -> None:
    response = await client.get(
        "/v1/data-sources/role-script",
        params={"role": "lotse_reader", "database": "shop", "view": ["reporting.orders"]},
        headers=auth(jwks),
    )
    assert response.status_code == 200
    script = response.json()["script"]
    assert 'GRANT SELECT ON "reporting"."orders" TO "lotse_reader";' in script
    assert "default_transaction_read_only = on" in script


async def test_a_role_script_for_a_bad_name_is_refused(
    client: httpx.AsyncClient, jwks: Jwks, world: World
) -> None:
    response = await client.get(
        "/v1/data-sources/role-script",
        params={"role": "Robert'); DROP", "database": "shop", "view": ["reporting.orders"]},
        headers=auth(jwks),
    )
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_role_script"


async def test_without_a_key_connecting_answers_not_configured(
    jwks: Jwks, world: World, admin: asyncpg.Connection
) -> None:
    unkeyed = make_settings(jwks, crypto_local_key=None, datasource_allowed_networks=ALLOW_LOOPBACK)
    async with other_app(unkeyed) as http:
        response = await post(http, jwks, source())
        assert response.status_code == 503
        assert response.json()["code"] == "not_configured"
        # The rest of the API runs as before.
        assert (await http.get("/v1/data-sources", headers=auth(jwks))).status_code == 200
    assert await stored_rows(admin) == []


def test_a_malformed_key_stops_startup(jwks: Jwks) -> None:
    async def start() -> None:
        async with other_app(make_settings(jwks, crypto_local_key="not-base64!")):
            pass

    with pytest.raises(ValueError, match="LOTSE_CRYPTO_LOCAL_KEY"):
        asyncio.run(start())
