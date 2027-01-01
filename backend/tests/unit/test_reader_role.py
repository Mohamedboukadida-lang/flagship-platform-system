"""The reader-role script (modules/datasources/reader_role.py). What the role can do is tested
against Postgres in tests/integration/test_shop.py; here, what the script says."""

import pytest

from lotse.modules.datasources.reader_role import InvalidReaderRole, reader_role_script


def script() -> str:
    return reader_role_script(
        "shop_reader", "lotse_shop", ["reporting.orders", "reporting.products", "sales.regions"]
    )


def test_the_role_gets_no_privileges_of_its_own_and_no_password() -> None:
    text = script()
    assert (
        'ALTER ROLE "shop_reader" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION '
        "NOBYPASSRLS NOINHERIT CONNECTION LIMIT 5;" in text
    )
    statements = [line for line in text.splitlines() if not line.startswith("--")]
    assert not [line for line in statements if "password" in line.lower()]
    assert '-- psql with: \\password "shop_reader"' in text


def test_the_role_is_read_only_with_short_timeouts_by_default() -> None:
    text = script()
    assert 'ALTER ROLE "shop_reader" SET default_transaction_read_only = on;' in text
    assert 'ALTER ROLE "shop_reader" SET statement_timeout = 5000;' in text
    assert 'ALTER ROLE "shop_reader" SET idle_in_transaction_session_timeout = 10000;' in text


def test_grants_cover_the_views_and_nothing_else() -> None:
    grants = [line for line in script().splitlines() if line.startswith("GRANT")]
    assert grants == [
        'GRANT CONNECT ON DATABASE "lotse_shop" TO "shop_reader";',
        'GRANT USAGE ON SCHEMA "reporting" TO "shop_reader";',
        'GRANT USAGE ON SCHEMA "sales" TO "shop_reader";',
        'GRANT SELECT ON "reporting"."orders" TO "shop_reader";',
        'GRANT SELECT ON "reporting"."products" TO "shop_reader";',
        'GRANT SELECT ON "sales"."regions" TO "shop_reader";',
    ]


def test_unqualified_names_resolve_to_the_views_schemas() -> None:
    assert 'ALTER ROLE "shop_reader" SET search_path = "reporting", "sales";' in script()


def test_the_role_is_created_only_when_missing() -> None:
    text = script()
    assert "IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'shop_reader') THEN" in text
    assert text.count("CREATE ROLE") == 1


def test_limits_can_be_chosen() -> None:
    text = reader_role_script(
        "r",
        "d",
        ["s.v"],
        connection_limit=2,
        statement_timeout_ms=1500,
        idle_in_transaction_timeout_ms=3000,
    )
    assert "CONNECTION LIMIT 2;" in text
    assert "statement_timeout = 1500;" in text
    assert "idle_in_transaction_session_timeout = 3000;" in text


@pytest.mark.parametrize(
    ("role", "database", "views", "message"),
    [
        ('r"; DROP TABLE x; --', "d", ["s.v"], "the role name must be"),
        ("Reader", "d", ["s.v"], "the role name must be"),
        ("r" * 64, "d", ["s.v"], "the role name must be"),
        ("pg_reader", "d", ["s.v"], "reserved"),
        ("public", "d", ["s.v"], "reserved"),
        ("r", "d'x", ["s.v"], "the database name must be"),
        ("r", "d", [], "at least one view"),
        ("r", "d", ["orders"], "schema.view"),
        ("r", "d", ["s.v.w"], "a view name must be"),
        ("r", "d", ["s.v;x"], "a view name must be"),
        ("r", "d", ['"s".v'], "a schema name must be"),
        ("r", "d", ["a.orders", "b.orders"], "appears twice"),
    ],
)
def test_unsafe_names_are_refused(role: str, database: str, views: list[str], message: str) -> None:
    with pytest.raises(InvalidReaderRole, match=message):
        reader_role_script(role, database, views)


@pytest.mark.parametrize(
    ("limits", "message"),
    [
        ({"connection_limit": 0}, "connection limit"),
        ({"connection_limit": 21}, "connection limit"),
        ({"statement_timeout_ms": 99}, "statement timeout"),
        ({"statement_timeout_ms": 60001}, "statement timeout"),
        ({"idle_in_transaction_timeout_ms": 999}, "idle-in-transaction"),
    ],
)
def test_limits_out_of_range_are_refused(limits: dict[str, int], message: str) -> None:
    with pytest.raises(InvalidReaderRole, match=message):
        reader_role_script("r", "d", ["s.v"], **limits)
