"""What a connection must show before its source is stored (spec section 11, connecting).

Run over one connection as the tenant's role. `check_read_only` refuses a role that could
change anything, by several independent signs, since a read-only default alone can be
switched off by the session: its attributes, its memberships in the built-in roles that
reach the server's files or every table, the read-only default, a write the database must
refuse, and its privileges on every relation, sequence and schema it could name. `reflect`
reads what the role can see, which is what the allowlist may later choose from (slice 4).
"""

from dataclasses import dataclass, field
from typing import Any, Literal

from lotse.core.external_db import Connection, QueryFailed

MAX_TABLES = 500
MAX_COLUMNS = 5000

# 25006: read_only_sql_transaction; 42501: insufficient_privilege.
_WRITE_REFUSED = frozenset({"25006", "42501"})

_ROLE = (
    "SELECT r.rolsuper, r.rolcreaterole, r.rolcreatedb, r.rolreplication, r.rolbypassrls, "
    "pg_has_role(current_user, 'pg_read_server_files', 'MEMBER') AS read_files, "
    "pg_has_role(current_user, 'pg_write_server_files', 'MEMBER') AS write_files, "
    "pg_has_role(current_user, 'pg_execute_server_program', 'MEMBER') AS run_programs, "
    "pg_has_role(current_user, 'pg_write_all_data', 'MEMBER') AS write_all, "
    "current_setting('default_transaction_read_only') AS read_only_default "
    "FROM pg_roles r WHERE r.rolname = current_user"
)

# Every relation, sequence and schema outside the system schemas. Written out in full, as
# every query here: no SQL is assembled from pieces.
_PRIVILEGES = (
    "SELECT "
    "(SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    " WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') "
    "  AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
    "  AND n.nspname NOT LIKE 'pg\\_toast%' AND n.nspname NOT LIKE 'pg\\_temp\\_%' "
    "  AND (has_any_column_privilege(c.oid, 'INSERT, UPDATE') "
    "       OR has_table_privilege(c.oid, 'DELETE, TRUNCATE, TRIGGER'))) AS relations, "
    "(SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    " WHERE c.relkind = 'S' "
    "  AND n.nspname NOT IN ('pg_catalog', 'information_schema') "
    "  AND n.nspname NOT LIKE 'pg\\_toast%' AND n.nspname NOT LIKE 'pg\\_temp\\_%' "
    # CASE: the planner may test a row before its relkind, and the function fails on a
    # relation that is not a sequence.
    "  AND CASE WHEN c.relkind = 'S' THEN has_sequence_privilege(c.oid, 'USAGE, UPDATE') "
    "      ELSE false END) AS sequences, "
    "(SELECT count(*) FROM pg_namespace n "
    " WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') "
    "  AND n.nspname NOT LIKE 'pg\\_toast%' AND n.nspname NOT LIKE 'pg\\_temp\\_%' "
    "  AND has_schema_privilege(n.oid, 'CREATE')) AS schemas, "
    "has_database_privilege(current_database(), 'CREATE') AS database"
)

# One row more than MAX_COLUMNS, so a larger schema shows.
_REFLECT = (
    "SELECT c.table_schema, c.table_name, t.table_type, c.column_name, c.data_type, "
    "c.is_nullable "
    "FROM information_schema.columns c "
    "JOIN information_schema.tables t "
    "  ON t.table_schema = c.table_schema AND t.table_name = c.table_name "
    "WHERE c.table_schema NOT IN ('pg_catalog', 'information_schema') "
    "  AND c.table_schema NOT LIKE 'pg\\_temp\\_%' "
    "  AND t.table_type IN ('BASE TABLE', 'VIEW', 'FOREIGN') "
    "ORDER BY c.table_schema, c.table_name, c.ordinal_position "
    "LIMIT $1"
)

_KINDS = {"BASE TABLE": "table", "VIEW": "view", "FOREIGN": "foreign"}

Check = Literal[
    "role_attributes",
    "builtin_roles",
    "read_only_default",
    "write_probe",
    "write_privileges",
]


class CanWrite(Exception):
    """The role could change something. `check` names the sign that showed it."""

    def __init__(self, check: Check) -> None:
        super().__init__(check)
        self.check = check


class SchemaRefused(Exception):
    def __init__(self, reason: Literal["nothing_visible", "schema_too_large"]) -> None:
        super().__init__(reason)
        self.reason = reason


async def check_read_only(connection: Connection) -> None:
    """Raises CanWrite unless every sign says the role cannot write."""
    role = await connection.fetchrow(_ROLE)
    if role is None:  # the role is gone between login and this query
        raise CanWrite("role_attributes")
    if any(role[k] for k in ("rolsuper", "rolcreaterole", "rolcreatedb", "rolreplication")):
        raise CanWrite("role_attributes")
    if role["rolbypassrls"]:
        raise CanWrite("role_attributes")
    if any(role[k] for k in ("read_files", "write_files", "run_programs", "write_all")):
        raise CanWrite("builtin_roles")
    if role["read_only_default"] != "on":
        raise CanWrite("read_only_default")
    await _write_probe(connection)
    privileges = await connection.fetchrow(_PRIVILEGES)
    if privileges is None or any(privileges[k] for k in privileges):
        raise CanWrite("write_privileges")


async def _write_probe(connection: Connection) -> None:
    """A harmless write in a transaction that is always rolled back: it must be refused."""
    await connection.execute("BEGIN")
    try:
        await connection.execute("CREATE TEMPORARY TABLE lotse_write_probe (x integer)")
    except QueryFailed as exc:
        if exc.sqlstate not in _WRITE_REFUSED:
            raise
    else:
        raise CanWrite("write_probe")
    finally:
        await connection.execute("ROLLBACK")


async def reflect(connection: Connection) -> list[dict[str, Any]]:
    """The tables, views and foreign tables the role can see, with their columns in order."""
    rows = await connection.fetch(_REFLECT, MAX_COLUMNS + 1)
    if len(rows) > MAX_COLUMNS:
        raise SchemaRefused("schema_too_large")
    tables: dict[tuple[str, str], _Table] = {}
    for row in rows:
        key = (row["table_schema"], row["table_name"])
        table = tables.get(key)
        if table is None:
            table = tables[key] = _Table(key[0], key[1], _KINDS[row["table_type"]])
        table.columns.append(
            {
                "name": row["column_name"],
                "type": row["data_type"],
                "nullable": row["is_nullable"] == "YES",
            }
        )
    if not tables:
        raise SchemaRefused("nothing_visible")
    if len(tables) > MAX_TABLES:
        raise SchemaRefused("schema_too_large")
    return [t.as_dict() for t in tables.values()]


@dataclass
class _Table:
    schema: str
    name: str
    kind: str
    columns: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "name": self.name,
            "kind": self.kind,
            "columns": self.columns,
        }
