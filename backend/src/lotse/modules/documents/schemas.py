import base64
import binascii
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, Field, StringConstraints

MAX_FILE_BYTES = 25 * 1024 * 1024  # spec section 8: bounded memory and parse time

# The types the M1 parsers read (slice 6). DOCX and HTML join when their parsers do.
Mime = Literal["application/pdf", "text/markdown", "text/plain"]

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


def _sha256(value: str) -> str:
    try:
        raw = base64.b64decode(value, validate=True)
    except binascii.Error as exc:
        raise ValueError("must be base64") from exc
    if len(raw) != 32:
        raise ValueError("must be the base64 of 32 bytes")
    return value


Sha256 = Annotated[str, StringConstraints(min_length=44, max_length=44), AfterValidator(_sha256)]


class CollectionCreate(BaseModel):
    name: Name
    visibility: Literal["tenant", "restricted"] = "tenant"


class CollectionOut(BaseModel):
    id: UUID
    name: str
    visibility: str
    created_at: datetime


class CollectionPage(BaseModel):
    items: list[CollectionOut]
    next_cursor: str | None


class DocumentCreate(BaseModel):
    title: Title
    mime: Mime
    bytes: int = Field(gt=0, le=MAX_FILE_BYTES)
    sha256: Sha256 = Field(description="Base64 SHA-256 of the file, as S3 checksums use")


class DocumentOut(BaseModel):
    id: UUID
    collection_id: UUID
    title: str
    status: str
    current_version: int
    created_at: datetime
    # Why ingestion failed, written for the uploader (migration 0005); set only when `failed`.
    failure_reason: str | None = None


class DocumentPage(BaseModel):
    items: list[DocumentOut]
    next_cursor: str | None


class UploadOut(BaseModel):
    """Send the file with `PUT url` and exactly these headers; the store rejects any other body."""

    url: str
    method: Literal["PUT"] = "PUT"
    headers: dict[str, str]
    expires_at: datetime


class DocumentRegistered(BaseModel):
    document: DocumentOut
    # None when this file is already being ingested or is ready: nothing to upload.
    upload: UploadOut | None


class PassageOut(BaseModel):
    """The text a citation points at, for the console's citation popover."""

    chunk_id: UUID
    document_id: UUID
    title: str
    heading_path: str
    content: str
    version: int
    # False once a newer version of the document is current: the answer quoted older text.
    current: bool
