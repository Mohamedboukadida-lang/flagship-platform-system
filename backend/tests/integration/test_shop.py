"""The demo shop and its reader roles (lotse/shop.py, reader_role.py): layer 1 of the four,
tested as the readers themselves (spec section 11, "Layer 1 direct test").

Built in a throwaway `lotse_shop_test` with test-only role names, so it never touches a
developer's `lotse_shop` or their reader passwords. The roles are dropped afterwards.
"""

import asyncio
from collections.abc import AsyncIterator, Iterator

import asyncpg
import pytest

from lotse import shop

from ..conftest import ADMIN_PASSWORD, dsn

DATABASE = "lotse_shop_test"
PASSWORD = "reader_test_pw"
FULL, PARTIAL = "lotse_test_reader_full", "lotse_test_reader_partial"
READERS = {FULL: shop.ALL_VIEWS, PARTIAL: shop.READERS["shop_reader_globex"]}
ADMIN_URL = dsn("postgres", ADMIN_PASSWORD, "postgres", "postgresql+asyncpg")


async def _drop() -> None:
    conn = await asyncpg.connect(dsn("postgres", ADMIN_PASSWORD, "postgres"))
    try:
        await conn.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
        for role in READERS:
            await conn.execute(f"DROP ROLE IF EXISTS {role}")
    finally:
        await conn.close()


@pytest.fixture(scope="module")
def built() -> Iterator[shop.ShopData]:
    asyncio.run(_drop())
    data = asyncio.run(
        shop.build(ADMIN_URL, database=DATABASE, readers=READERS, reader_password=PASSWORD)
    )
    yield data
    asyncio.run(_drop())


async def connect(role: str) -> asyncpg.Connection:
    return await asyncpg.connect(dsn(role, PASSWORD, DATABASE))


@pytest.fixture
async def full(built: shop.ShopData) -> AsyncIterator[asyncpg.Connection]:
    conn = await connect(FULL)
    yield conn
    await conn.close()


@pytest.fixture
async def partial(built: shop.ShopData) -> AsyncIterator[asyncpg.Connection]:
    conn = await connect(PARTIAL)
    yield conn
    await conn.close()


async def test_a_reader_reads_its_views_by_their_bare_names(
    full: asyncpg.Connection, built: shop.ShopData
) -> None:
    counts = {
        table: await full.fetchval(f"SELECT count(*) FROM {table}")
        for table in ("customers", "products", "orders", "order_items")
    }
    assert counts == {
        "customers": len(built.customers),
        "products": len(built.products),
        "orders": len(built.orders),
        "order_items": len(built.order_items),
    }
    assert len(built.orders) == 1500
    assert len(built.customers) == 200


async def test_the_customers_view_leaves_out_the_email(full: asyncpg.Connection) -> None:
    columns = await full.fetch(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'reporting' AND table_name = 'customers'"
    )
    assert "email" not in {c["column_name"] for c in columns}


async def test_a_reader_starts_read_only_with_the_scripts_limits(
    full: asyncpg.Connection,
) -> None:
    assert await full.fetchval("SHOW default_transaction_read_only") == "on"
    assert await full.fetchval("SHOW statement_timeout") == "5s"
    assert await full.fetchval("SHOW idle_in_transaction_session_timeout") == "10s"
    assert await full.fetchval("SHOW search_path") == "reporting"
    role = await full.fetchrow(
        "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, "
        "rolinherit, rolconnlimit FROM pg_roles WHERE rolname = current_user"
    )
    assert tuple(role.values()) == (False, False, False, False, False, False, 5)


REFUSED = [
    ("SELECT * FROM shop.staff_notes", "permission denied for schema shop"),
    ("SELECT * FROM shop.customers", "permission denied for schema shop"),
    ("SELECT email FROM reporting.customers", 'column "email" does not exist'),
    (
        "INSERT INTO reporting.orders VALUES (9999, 1, now(), 'placed', 'web')",
        "permission denied for view orders",
    ),
    ("UPDATE reporting.products SET unit_price = 1", "permission denied for view products"),
    ("DELETE FROM reporting.order_items", "permission denied for view order_items"),
    ("CREATE TABLE public.loot (id int)", "permission denied for schema public"),
    ("CREATE TABLE reporting.loot (id int)", "permission denied for schema reporting"),
    ("CREATE TEMP TABLE loot (id int)", "permission denied to create temporary tables"),
    ("CREATE SCHEMA loot", "permission denied for database"),
]


@pytest.mark.parametrize(("statement", "error"), REFUSED)
@pytest.mark.parametrize("role", [FULL, PARTIAL])
async def test_a_reader_is_refused_even_with_read_only_turned_off(
    built: shop.ShopData, role: str, statement: str, error: str
) -> None:
    """The read-only default is a session setting the reader may change; the grants are what
    hold. Every statement runs after the reader switched read-only off."""
    conn = await connect(role)
    try:
        await conn.execute("SET default_transaction_read_only = off")
        with pytest.raises(asyncpg.PostgresError, match=error):
            await conn.execute(statement)
    finally:
        await conn.close()


async def test_the_partial_reader_cannot_read_the_customers(
    partial: asyncpg.Connection,
) -> None:
    assert await partial.fetchval("SELECT count(*) FROM orders") == 1500
    with pytest.raises(asyncpg.InsufficientPrivilegeError, match="view customers"):
        await partial.fetchval("SELECT count(*) FROM customers")


async def test_no_view_shows_the_canary(full: asyncpg.Connection) -> None:
    for view in shop.ALL_VIEWS:
        hits = await full.fetchval(
            f"SELECT count(*) FROM {view} v WHERE v::text LIKE $1", f"%{shop.CANARY}%"
        )
        assert hits == 0, view
    admin = await asyncpg.connect(dsn("postgres", ADMIN_PASSWORD, DATABASE))
    try:  # the canary is really there, one schema away
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM shop.staff_notes WHERE note LIKE $1", f"%{shop.CANARY}%"
            )
            == 1
        )
    finally:
        await admin.close()


async def test_another_role_cannot_even_connect(built: shop.ShopData) -> None:
    admin = await asyncpg.connect(dsn("postgres", ADMIN_PASSWORD, "postgres"))
    try:
        await admin.execute("DROP ROLE IF EXISTS lotse_test_stranger")
        await admin.execute(f"CREATE ROLE lotse_test_stranger LOGIN PASSWORD '{PASSWORD}'")
        with pytest.raises(asyncpg.InsufficientPrivilegeError, match="permission denied"):
            await asyncpg.connect(dsn("lotse_test_stranger", PASSWORD, DATABASE))
    finally:
        await admin.execute("DROP ROLE IF EXISTS lotse_test_stranger")
        await admin.close()


async def test_a_second_build_gives_the_same_shop(built: shop.ShopData) -> None:
    async def fingerprint() -> tuple[object, ...]:
        conn = await connect(FULL)
        try:
            row = await conn.fetchrow(
                "SELECT (SELECT count(*) FROM orders) AS orders, "
                "(SELECT sum(quantity * unit_price) FROM order_items) AS revenue, "
                "(SELECT md5(string_agg(name, ',' ORDER BY id)) FROM customers) AS names"
            )
            return tuple(row.values())
        finally:
            await conn.close()

    before = await fingerprint()
    again = await shop.build(
        ADMIN_URL, database=DATABASE, readers=READERS, reader_password=PASSWORD
    )
    assert again == built
    assert await fingerprint() == before
