"""The script a tenant admin runs to create Lotse's read-only role (spec section 11, layer 1).

The first of the four layers is the tenant's own database: a role that can read chosen views
and nothing else. The API shows this script when an admin connects a source (slice 3), and
`python -m lotse.shop` runs the same script for the demo database, so what the demo proves
is what a tenant gets.

The role gets no password here: the admin sets one with psql's `\\password`, which sends it
hashed, so it never appears in a script, a shell history or a server log. Running the script
again changes nothing.

Generated SQL names tables without a schema (the validator refuses qualified names, slice
5), so the role's `search_path` is the views' schemas, and a view name may appear only once
across them.
"""

import re
from collections.abc import Sequence

_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")


class InvalidReaderRole(ValueError):
    """The requested role, database or views cannot be scripted safely."""


def _name(value: str, what: str) -> str:
    if not _NAME.fullmatch(value):
        raise InvalidReaderRole(
            f"{what} must be lower-case letters, digits and underscores, at most 63, "
            "starting with a letter or underscore"
        )
    return value


def _ident(value: str) -> str:
    return f'"{value}"'


def reader_role_script(
    role: str,
    database: str,
    views: Sequence[str],
    *,
    connection_limit: int = 5,
    statement_timeout_ms: int = 5000,
    idle_in_transaction_timeout_ms: int = 10000,
) -> str:
    """SQL that creates or updates `role`: login, no privileges of its own, read-only by
    default, short timeouts, and `SELECT` on `views` ("schema.view") only."""
    statements = reader_role_statements(
        role,
        database,
        views,
        connection_limit=connection_limit,
        statement_timeout_ms=statement_timeout_ms,
        idle_in_transaction_timeout_ms=idle_in_transaction_timeout_ms,
    )
    header = [
        f"-- Read-only role for Lotse on database {database}. Run as the database's owner or",
        "-- a superuser; running it again changes nothing. Then set the role's password in",
        f"-- psql with: \\password {_ident(role)}",
    ]
    return "\n".join(header + [f"{statement};" for statement in statements]) + "\n"


def reader_role_statements(
    role: str,
    database: str,
    views: Sequence[str],
    *,
    connection_limit: int = 5,
    statement_timeout_ms: int = 5000,
    idle_in_transaction_timeout_ms: int = 10000,
) -> list[str]:
    """The script's statements one by one, without their semicolons, for a driver that runs
    one statement per call."""
    _name(role, "the role name")
    if role.startswith("pg_") or role == "public":
        raise InvalidReaderRole("the role name is reserved by PostgreSQL")
    _name(database, "the database name")
    if not views:
        raise InvalidReaderRole("name at least one view")
    qualified: list[tuple[str, str]] = []
    for view in views:
        schema, dot, name = view.partition(".")
        if not dot:
            raise InvalidReaderRole("a view is named as schema.view")
        qualified.append((_name(schema, "a schema name"), _name(name, "a view name")))
    names = [name for _, name in qualified]
    if len(set(names)) != len(names):
        raise InvalidReaderRole("a view name appears twice; queries name views without a schema")
    if not 1 <= connection_limit <= 20:
        raise InvalidReaderRole("the connection limit is between 1 and 20")
    if not 100 <= statement_timeout_ms <= 60000:
        raise InvalidReaderRole("the statement timeout is between 100 ms and 60 s")
    if not 1000 <= idle_in_transaction_timeout_ms <= 300000:
        raise InvalidReaderRole("the idle-in-transaction timeout is between 1 s and 5 min")

    r = _ident(role)
    schemas = list(dict.fromkeys(schema for schema, _ in qualified))
    return [
        "DO $$\n"
        "BEGIN\n"
        f"  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{role}') THEN\n"
        f"    CREATE ROLE {r} LOGIN;\n"
        "  END IF;\n"
        "END\n"
        "$$",
        f"ALTER ROLE {r} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS "
        f"NOINHERIT CONNECTION LIMIT {connection_limit}",
        f"ALTER ROLE {r} SET default_transaction_read_only = on",
        f"ALTER ROLE {r} SET statement_timeout = {statement_timeout_ms}",
        f"ALTER ROLE {r} SET idle_in_transaction_session_timeout = "
        f"{idle_in_transaction_timeout_ms}",
        f"ALTER ROLE {r} SET search_path = {', '.join(_ident(s) for s in schemas)}",
        f"GRANT CONNECT ON DATABASE {_ident(database)} TO {r}",
        *(f"GRANT USAGE ON SCHEMA {_ident(s)} TO {r}" for s in schemas),
        *(f"GRANT SELECT ON {_ident(s)}.{_ident(v)} TO {r}" for s, v in qualified),
    ]
