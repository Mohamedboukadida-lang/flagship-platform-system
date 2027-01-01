"""Thin router: parse, call the service, map the result."""

import ipaddress
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status

from lotse.core import audit, db
from lotse.core.auth import Principal, get_principal
from lotse.core.errors import Conflict, NotConfigured, NotFound
from lotse.core.idempotency import KEY_MAX, KEY_MIN, request_hash
from lotse.core.ids import new_id
from lotse.core.resources import Resources
from lotse.modules.datasources import service
from lotse.modules.datasources.schemas import (
    DataSourceCreate,
    DataSourceOut,
    DataSourcePage,
    RoleScript,
)

router = APIRouter(tags=["data-sources"])

PrincipalDep = Annotated[Principal, Depends(get_principal)]
SessionDep = db.TenantSession
IdempotencyKey = Annotated[
    str, Header(alias="Idempotency-Key", min_length=KEY_MIN, max_length=KEY_MAX)
]
_IN_PROGRESS = "A request with this Idempotency-Key is still in progress"


def get_resources(request: Request) -> Resources:
    resources: Resources = request.app.state.resources
    return resources


ResourcesDep = Annotated[Resources, Depends(get_resources)]


def _actor(request: Request, principal: Principal) -> audit.Actor:
    host = request.client.host if request.client else None
    try:
        ip = str(ipaddress.ip_address(host)) if host else None
    except ValueError:  # a test client or a socket name, not an address
        ip = None
    return audit.Actor(user_id=principal.user_id, ip=ip)


@router.get("/data-sources/role-script", response_model=RoleScript)
async def role_script(
    principal: PrincipalDep,
    role: Annotated[str, Query(min_length=1, max_length=63)],
    database: Annotated[str, Query(min_length=1, max_length=63)],
    view: Annotated[list[str], Query(min_length=1, max_length=200)],
) -> RoleScript:
    """The SQL that creates the read-only role for `database`, with `SELECT` on each `view`
    ("schema.view"). The admin runs it, then sets the password with psql's `\\password`."""
    return service.role_script(principal, role, database, view)


@router.post("/data-sources", response_model=DataSourceOut, status_code=status.HTTP_201_CREATED)
async def connect(
    body: DataSourceCreate,
    key: IdempotencyKey,
    request: Request,
    principal: PrincipalDep,
    resources: ResourcesDep,
) -> DataSourceOut:
    """Connects a tenant database: the address is checked, the role must be unable to
    write, and its visible schema is read. Refused with 422 `data_source_refused` and a
    `reason`. The connection details are stored encrypted and never returned."""
    principal.require(service.PERMISSION)
    if resources.keyring is None:
        raise NotConfigured(
            "no crypto key", public_detail="Data sources need an encryption key (not configured)"
        )
    keys, source_id = resources.idempotency, new_id()
    claim = (principal.tenant_id, principal.user_id, "datasource.connect", key)
    # Without the password: it never reaches Redis, not even hashed.
    first = await keys.claim(*claim, request_hash(body.model_dump(exclude={"password"})), source_id)
    sessions = resources.session_factory
    if first != source_id:
        async with db.tenant_session_for(sessions, principal.tenant_id, principal.user_id) as s:
            try:
                return await service.get_source(s, principal, first)
            except NotFound:
                raise Conflict(
                    "replayed data source not stored yet", public_detail=_IN_PROGRESS
                ) from None
    deps = service.ConnectDeps(
        sessions=sessions,
        keyring=resources.keyring,
        allowed=resources.external_pools.allowed,
        timeout=resources.external_pools.timeout,
    )
    try:
        return await service.connect(deps, principal, source_id, body, _actor(request, principal))
    except BaseException:
        await keys.release(*claim, source_id)
        raise


@router.get("/data-sources", response_model=DataSourcePage)
async def list_sources(
    principal: PrincipalDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[UUID | None, Query()] = None,
) -> DataSourcePage:
    """The tenant's data sources, oldest first. Pass `next_cursor` back as `cursor`."""
    return await service.list_sources(session, principal, limit=limit, cursor=cursor)


@router.get("/data-sources/{source_id}", response_model=DataSourceOut)
async def get_source(
    source_id: UUID, principal: PrincipalDep, session: SessionDep
) -> DataSourceOut:
    """One data source with the tables and views its role could see when it was connected."""
    return await service.get_source(session, principal, source_id)


@router.delete(
    "/data-sources/{source_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def delete_source(
    source_id: UUID,
    request: Request,
    principal: PrincipalDep,
    session: SessionDep,
    resources: ResourcesDep,
) -> None:
    """Deletes the source and its verified examples. The audit log keeps the record."""
    await service.delete_source(
        session, principal, resources.external_pools, source_id, _actor(request, principal)
    )
