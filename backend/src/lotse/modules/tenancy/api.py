"""Thin router: parse, call the service, map the result."""

from typing import Annotated

from fastapi import APIRouter, Depends

from lotse.core.auth import Identity, Principal, get_identity, get_principal
from lotse.core.db import PlatformDB, get_platform_db
from lotse.modules.tenancy import service
from lotse.modules.tenancy.schemas import MeOut, TenantList

router = APIRouter(tags=["tenancy"])


@router.get("/me", response_model=MeOut)
async def me(
    principal: Annotated[Principal, Depends(get_principal)],
    platform: Annotated[PlatformDB, Depends(get_platform_db)],
) -> MeOut:
    """Current user, the tenant named by X-Tenant, role, permissions, and all memberships."""
    return await service.get_me(platform, principal)


@router.get("/tenants", response_model=TenantList)
async def tenants(
    identity: Annotated[Identity, Depends(get_identity)],
    platform: Annotated[PlatformDB, Depends(get_platform_db)],
) -> TenantList:
    """The tenants the caller belongs to. Needs only the token: X-Tenant is not read, so the
    console can call it before the user picks a tenant."""
    return await service.list_tenants(platform, identity)
