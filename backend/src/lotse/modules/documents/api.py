"""Thin router: parse, call the service, map the result."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status

from lotse.core.auth import Principal, get_principal
from lotse.core.db import TenantSession
from lotse.core.storage import ObjectStore
from lotse.modules.documents import service
from lotse.modules.documents.schemas import (
    CollectionCreate,
    CollectionOut,
    CollectionPage,
    DocumentCreate,
    DocumentOut,
    DocumentPage,
    DocumentRegistered,
    PassageOut,
)

router = APIRouter(tags=["documents"])

PrincipalDep = Annotated[Principal, Depends(get_principal)]
SessionDep = TenantSession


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


@router.get("/collections/{collection_id}/documents", response_model=DocumentPage)
async def list_documents(
    collection_id: UUID,
    principal: PrincipalDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[UUID | None, Query()] = None,
) -> DocumentPage:
    """The collection's documents, newest first, with their ingest status. Pass
    `next_cursor` back as `cursor` for the next page."""
    return await service.list_documents(
        session, principal, collection_id, limit=limit, cursor=cursor
    )


@router.get("/documents/{document_id}/chunks/{chunk_id}", response_model=PassageOut)
async def get_passage(
    document_id: UUID, chunk_id: UUID, principal: PrincipalDep, session: SessionDep
) -> PassageOut:
    """The passage a citation points at. 404 once the caller may no longer read it, or once
    re-ingesting the document removed it."""
    return await service.get_passage(session, principal, document_id, chunk_id)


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
