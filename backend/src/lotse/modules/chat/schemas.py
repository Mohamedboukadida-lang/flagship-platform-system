"""Request and response bodies of the chat API (spec section 7)."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

Title = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
# A question, not a document: long pastes belong in a collection.
Content = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
Comment = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


class ThreadCreate(BaseModel):
    title: Title = ""


class ThreadOut(BaseModel):
    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class ThreadPage(BaseModel):
    items: list[ThreadOut]
    next_cursor: str | None


class MessageCreate(BaseModel):
    content: Content


class CitationOut(BaseModel):
    sentence: int  # index of the sentence in the answer, from 0
    chunk_id: UUID
    document_id: UUID
    title: str


class MessageOut(BaseModel):
    id: UUID
    role: Literal["user", "assistant"]
    content: str
    created_at: datetime
    # An answer's sentences, which `citations[].sentence` indexes; empty for a user message, an
    # abstention, and an answer stored before sentences were recorded (then show `content`).
    sentences: list[str] = Field(default_factory=list)
    # Only for sources the caller may still read: a revoked source hides the citation, not
    # the text.
    citations: list[CitationOut] = Field(default_factory=list)


class MessagePage(BaseModel):
    items: list[MessageOut]
    next_cursor: str | None


class FeedbackCreate(BaseModel):
    rating: Literal["up", "down"]
    comment: Comment = ""
