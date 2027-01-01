"""Data sources (M5 slice 3, spec section 11): connect, list, read, delete, the role script.

Connecting checks the tenant's database before anything is stored: its address (the guard in
`core/external_db.py`), a login, the read-only checks and the reflected schema, all over one
connection with a deadline. The network work holds no transaction. Only then is the target
encrypted under the tenant's data key and stored, with its audit row, in one transaction.
"""

import asyncio
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lotse.core import audit, external_db
from lotse.core.auth import Principal
from lotse.core.crypto import Keyring, SqlKeyStore
from lotse.core.db import tenant_session_for
from lotse.core.errors import AppError, Conflict, NotFound
from lotse.modules.datasources import checks
from lotse.modules.datasources.reader_role import InvalidReaderRole, reader_role_script
from lotse.modules.datasources.schemas import (
    DataSourceCreate,
    DataSourceOut,
    DataSourcePage,
    DataSourceSummary,
    RoleScript,
    TableOut,
)

log = logging.getLogger(__name__)

PERMISSION = "datasources:manage"


class DataSourceRefused(AppError):
    status, code, title = 422, "data_source_refused", "Data source refused"


class InvalidRoleScript(AppError):
    status, code, title = 422, "invalid_role_script", "Invalid role script request"


# Fixed texts: nothing from the driver, the server or the request reaches the client.
_REASONS = {
    "address_not_allowed": "The host resolves to an address that is not allowed",
    "host_not_found": "The host name does not resolve",
    "unreachable": "No PostgreSQL server answered at this host and port in time",
    "login_failed": "The server refused this user, password or database",
    "check_failed": "The checks could not run as this role",
    "can_write": "The role can change data; create it with the role script",
    "nothing_visible": "The role can see no table or view",
    "schema_too_large": (
        f"The role can see more than {checks.MAX_TABLES} tables or {checks.MAX_COLUMNS} columns"
    ),
}


def _refused(reason: str, check: str | None = None) -> DataSourceRefused:
    extra = {"reason": reason} if check is None else {"reason": reason, "check": check}
    log.info("data source refused", extra=extra)
    return DataSourceRefused(reason, public_detail=_REASONS[reason], extra=extra)


@dataclass(frozen=True)
class ConnectDeps:
    sessions: async_sessionmaker[AsyncSession]
    keyring: Keyring
    allowed: Sequence[external_db.IPNetwork]
    timeout: float


# Written out in full in each query: no SQL is assembled from pieces.
_INSERT = (
    "INSERT INTO data_sources "
    "(id, tenant_id, name, dsn_ciphertext, reflected_schema, created_by) "
    "VALUES (:id, app_tenant(), :name, :dsn, CAST(:schema AS jsonb), :user) "
    "ON CONFLICT (tenant_id, name) DO NOTHING "
    "RETURNING id, name, status, created_at, updated_at, reflected_schema, "
    "COALESCE(jsonb_array_length(reflected_schema -> 'tables'), 0) AS table_count"
)
_GET = (
    "SELECT id, name, status, created_at, updated_at, reflected_schema, "
    "COALESCE(jsonb_array_length(reflected_schema -> 'tables'), 0) AS table_count "
    "FROM data_sources WHERE id = :id"
)
_LIST = (
    "SELECT id, name, status, created_at, updated_at, "
    "COALESCE(jsonb_array_length(reflected_schema -> 'tables'), 0) AS table_count "
    "FROM data_sources "
    "WHERE (CAST(:cursor AS uuid) IS NULL OR id > CAST(:cursor AS uuid)) "
    "ORDER BY id LIMIT :limit"
)


async def connect(
    deps: ConnectDeps,
    principal: Principal,
    source_id: UUID,
    body: DataSourceCreate,
    actor: audit.Actor,
) -> DataSourceOut:
    """Checks the database and stores the source. Raises DataSourceRefused with a reason,
    or Conflict when the name is taken."""
    principal.require(PERMISSION)
    async with tenant_session_for(deps.sessions, principal.tenant_id, principal.user_id) as s:
        taken = await s.execute(
            text("SELECT 1 FROM data_sources WHERE name = :name"), {"name": body.name}
        )
        if taken.one_or_none() is not None:
            raise _name_taken()

    target = external_db.Target(
        host=body.host,
        port=body.port,
        database=body.database,
        user=body.user,
        password=body.password.get_secret_value(),
        tls=body.tls,
    )
    tables = await _inspect(target, deps)

    async with tenant_session_for(deps.sessions, principal.tenant_id, principal.user_id) as s:
        ciphertext = await deps.keyring.encrypt(
            SqlKeyStore(s), principal.tenant_id, "data_source_dsn", target.to_bytes()
        )
        row = (
            await s.execute(
                text(_INSERT),
                {
                    "id": source_id,
                    "name": body.name,
                    "dsn": ciphertext,
                    "schema": json.dumps({"tables": tables}, separators=(",", ":")),
                    "user": principal.user_id,
                },
            )
        ).one_or_none()
        if row is None:  # taken while the database was being checked
            raise _name_taken()
        await audit.record(
            s,
            actor,
            "datasource.connect",
            "data_source",
            source_id,
            {"name": body.name, "tables": len(tables)},
        )
    log.info("data source connected", extra={"data_source_id": str(source_id)})
    return _out(row._mapping)


async def _inspect(target: external_db.Target, deps: ConnectDeps) -> list[dict[str, Any]]:
    # A deadline for the whole check: resolving, logging in and every statement. Twice the
    # per-operation limit: one login and a few catalog queries.
    try:
        async with (
            asyncio.timeout(deps.timeout * 2),
            external_db.connect(
                target, allowed=deps.allowed, operation_seconds=deps.timeout
            ) as conn,
        ):
            await checks.check_read_only(conn)
            return await checks.reflect(conn)
    except (external_db.AddressRefused, external_db.ConnectFailed) as exc:
        raise _refused(exc.reason) from None
    except checks.CanWrite as exc:
        raise _refused("can_write", exc.check) from None
    except checks.SchemaRefused as exc:
        raise _refused(exc.reason) from None
    except external_db.QueryFailed:
        raise _refused("check_failed") from None
    except TimeoutError:
        raise _refused("unreachable") from None


def _name_taken() -> Conflict:
    return Conflict(public_detail="a data source with this name already exists")


def _out(row: Any) -> DataSourceOut:
    tables = [TableOut.model_validate(t) for t in row["reflected_schema"].get("tables", [])]
    return DataSourceOut(
        id=row["id"],
        name=row["name"],
        status=row["status"],
        table_count=row["table_count"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        tables=tables,
    )


async def get_source(session: AsyncSession, principal: Principal, source_id: UUID) -> DataSourceOut:
    principal.require(PERMISSION)
    row = (
        await session.execute(
            text(_GET),
            {"id": source_id},
        )
    ).one_or_none()
    if row is None:  # another tenant's source too: row-level security hides it
        raise NotFound("data source not found")
    return _out(row._mapping)


async def list_sources(
    session: AsyncSession, principal: Principal, *, limit: int, cursor: UUID | None
) -> DataSourcePage:
    """The tenant's sources, oldest first (ids are UUIDv7)."""
    principal.require(PERMISSION)
    rows = (
        await session.execute(
            text(_LIST),
            {"cursor": cursor, "limit": limit + 1},
        )
    ).all()
    items = [DataSourceSummary.model_validate(r, from_attributes=True) for r in rows[:limit]]
    more = len(rows) > limit
    return DataSourcePage(items=items, next_cursor=str(items[-1].id) if more else None)


async def delete_source(
    session: AsyncSession,
    principal: Principal,
    pools: external_db.Pools,
    source_id: UUID,
    actor: audit.Actor,
) -> None:
    """Deletes the source and its examples, and closes this process's pool for it."""
    principal.require(PERMISSION)
    row = (
        await session.execute(
            text("DELETE FROM data_sources WHERE id = :id RETURNING name"), {"id": source_id}
        )
    ).one_or_none()
    if row is None:
        raise NotFound("data source not found")
    await audit.record(
        session, actor, "datasource.delete", "data_source", source_id, {"name": row.name}
    )
    await pools.discard((principal.tenant_id, source_id))
    log.info("data source deleted", extra={"data_source_id": str(source_id)})


def role_script(principal: Principal, role: str, database: str, views: Sequence[str]) -> RoleScript:
    """The script an admin runs to create the read-only role (slice 2's generator)."""
    principal.require(PERMISSION)
    try:
        return RoleScript(script=reader_role_script(role, database, views))
    except InvalidReaderRole as exc:
        raise InvalidRoleScript(str(exc), public_detail=str(exc)) from None
