"""Thin router: parse, call the service, map the result."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from lotse.core.auth import Principal, get_principal
from lotse.core.db import tenant_session
from lotse.core.storage import ObjectStore
from lotse.modules.documents import service
from lotse.modules.documents.schemas import (
    CollectionCreate,
    CollectionOut,
    CollectionPage,
    DocumentCreate,
    DocumentOut,
    DocumentRegistered,
)

router = APIRouter(tags=["documents"])

PrincipalDep = Annotated[Principal, Depends(get_principal)]
# Committed before the response is sent, so a client that gets 201 or 202 can use what it
# made in its next request, and a failed commit answers 500. (The default for a dependency
# with yield is after the response.) `complete_upload` queues ingestion in the same
# transaction, so the job and the `processing` status commit or fail together.
SessionDep = Annotated[AsyncSession, Depends(tenant_session, scope="function")]


def get_object_store(request: Request) -> ObjectStore:
    objects: ObjectStore = request.app.state.resources.objects
    return objects


ObjectsDep = Annotated[ObjectStore, Depends(get_object_store)]


@router.get("/collections", response_model=CollectionPage)
async def list_collections(
    principal: PrincipalDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[UUID | None, Query()] = None,
) -> CollectionPage:
    """Collections the caller may see. Pass `next_cursor` back as `cursor` for the next page."""
    return await service.list_collections(session, principal, limit=limit, cursor=cursor)


@router.post("/collections", response_model=CollectionOut, status_code=status.HTTP_201_CREATED)
async def create_collection(
    body: CollectionCreate, principal: PrincipalDep, session: SessionDep
) -> CollectionOut:
    return await service.create_collection(session, principal, body)


@router.post(
    "/collections/{collection_id}/documents",
    response_model=DocumentRegistered,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"description": "The same file is already registered in this collection"}},
)
async def register_document(
    collection_id: UUID,
    body: DocumentCreate,
    response: Response,
    principal: PrincipalDep,
    session: SessionDep,
    objects: ObjectsDep,
) -> DocumentRegistered:
    """Register an upload. PUT the file to `upload.url` with `upload.headers`, then call
    `POST /v1/documents/{id}/complete`."""
    result, created = await service.register_document(
        session, principal, objects, collection_id, body
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return result


@router.post(
    "/documents/{document_id}/complete",
    response_model=DocumentOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def complete_upload(
    document_id: UUID, principal: PrincipalDep, session: SessionDep, objects: ObjectsDep
) -> DocumentOut:
    """Confirm the upload; ingestion runs in the background (status `processing`)."""
    return await service.complete_upload(session, principal, objects, document_id)
