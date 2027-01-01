"""The read-only checks and reflection (modules/datasources/checks.py) over a fake connection,
for the branches a real role cannot reach in the integration tests: a write probe that
succeeds, a probe that fails for another reason, and the size limits."""

from typing import Any

import pytest

from lotse.core.external_db import Connection, QueryFailed
from lotse.modules.datasources import checks
from lotse.modules.datasources.checks import CanWrite, SchemaRefused

SAFE_ROLE = {
    "rolsuper": False,
    "rolcreaterole": False,
    "rolcreatedb": False,
    "rolreplication": False,
    "rolbypassrls": False,
    "read_files": False,
    "write_files": False,
    "run_programs": False,
    "write_all": False,
    "read_only_default": "on",
}
NO_PRIVILEGES = {"relations": 0, "sequences": 0, "schemas": 0, "database": False}


class FakeConnection(Connection):
    def __init__(
        self,
        *,
        role: dict[str, Any] | None = None,
        privileges: dict[str, Any] | None = None,
        probe_error: str | None = "25006",
        rows: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(raw=None)
        self.role = SAFE_ROLE if role is None else role
        self.privileges = NO_PRIVILEGES if privileges is None else privileges
        self.probe_error = probe_error
        self.rows = rows or []
        self.executed: list[str] = []

    async def fetchrow(self, query: str, *args: object) -> dict[str, Any] | None:
        return self.role if query is checks._ROLE else self.privileges

    async def fetch(self, query: str, *args: object) -> list[dict[str, Any]]:
        return self.rows

    async def execute(self, query: str, *args: object) -> None:
        self.executed.append(query.split()[0])
        if query.startswith("CREATE") and self.probe_error is not None:
            raise QueryFailed(self.probe_error, "test")


async def test_a_safe_role_passes_and_the_probe_is_rolled_back() -> None:
    conn = FakeConnection()
    await checks.check_read_only(conn)
    assert conn.executed == ["BEGIN", "CREATE", "ROLLBACK"]


@pytest.mark.parametrize(
    "attribute",
    ["rolsuper", "rolcreaterole", "rolcreatedb", "rolreplication", "rolbypassrls"],
)
async def test_each_role_attribute_refuses(attribute: str) -> None:
    with pytest.raises(CanWrite) as refused:
        await checks.check_read_only(FakeConnection(role={**SAFE_ROLE, attribute: True}))
    assert refused.value.check == "role_attributes"


@pytest.mark.parametrize("membership", ["read_files", "write_files", "run_programs", "write_all"])
async def test_each_builtin_role_refuses(membership: str) -> None:
    with pytest.raises(CanWrite) as refused:
        await checks.check_read_only(FakeConnection(role={**SAFE_ROLE, membership: True}))
    assert refused.value.check == "builtin_roles"


async def test_a_probe_that_succeeds_refuses_and_is_rolled_back() -> None:
    conn = FakeConnection(probe_error=None)
    with pytest.raises(CanWrite) as refused:
        await checks.check_read_only(conn)
    assert refused.value.check == "write_probe"
    assert conn.executed == ["BEGIN", "CREATE", "ROLLBACK"]


async def test_a_probe_that_fails_for_another_reason_is_not_taken_as_read_only() -> None:
    conn = FakeConnection(probe_error="57014")  # query_canceled
    with pytest.raises(QueryFailed):
        await checks.check_read_only(conn)
    assert conn.executed[-1] == "ROLLBACK"


@pytest.mark.parametrize(
    "privilege", [{"relations": 1}, {"sequences": 1}, {"schemas": 1}, {"database": True}]
)
async def test_each_write_privilege_refuses(privilege: dict[str, Any]) -> None:
    conn = FakeConnection(privileges={**NO_PRIVILEGES, **privilege})
    with pytest.raises(CanWrite) as refused:
        await checks.check_read_only(conn)
    assert refused.value.check == "write_privileges"


def column(schema: str, table: str, name: str, kind: str = "VIEW") -> dict[str, Any]:
    return {
        "table_schema": schema,
        "table_name": table,
        "table_type": kind,
        "column_name": name,
        "data_type": "integer",
        "is_nullable": "NO",
    }


async def test_reflection_groups_columns_by_table_in_order() -> None:
    rows = [
        column("reporting", "orders", "id"),
        column("reporting", "orders", "total"),
        column("shop", "notes", "id", "BASE TABLE"),
    ]
    assert await checks.reflect(FakeConnection(rows=rows)) == [
        {
            "schema": "reporting",
            "name": "orders",
            "kind": "view",
            "columns": [
                {"name": "id", "type": "integer", "nullable": False},
                {"name": "total", "type": "integer", "nullable": False},
            ],
        },
        {
            "schema": "shop",
            "name": "notes",
            "kind": "table",
            "columns": [{"name": "id", "type": "integer", "nullable": False}],
        },
    ]


async def test_reflection_refuses_nothing_and_too_much() -> None:
    with pytest.raises(SchemaRefused, match="nothing_visible"):
        await checks.reflect(FakeConnection(rows=[]))
    many_columns = [column("s", "t", f"c{i}") for i in range(checks.MAX_COLUMNS + 1)]
    with pytest.raises(SchemaRefused, match="schema_too_large"):
        await checks.reflect(FakeConnection(rows=many_columns))
    many_tables = [column("s", f"t{i}", "c") for i in range(checks.MAX_TABLES + 1)]
    with pytest.raises(SchemaRefused, match="schema_too_large"):
        await checks.reflect(FakeConnection(rows=many_tables))
