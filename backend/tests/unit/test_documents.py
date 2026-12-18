import base64
import hashlib
from typing import Any, cast

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from lotse.core.auth import Principal
from lotse.core.errors import Forbidden
from lotse.core.ids import new_id
from lotse.core.storage import ObjectStore
from lotse.modules.documents import service
from lotse.modules.documents.schemas import (
    MAX_FILE_BYTES,
    CollectionCreate,
    DocumentCreate,
)

SHA = base64.b64encode(hashlib.sha256(b"file").digest()).decode()


def document(**overrides: Any) -> DocumentCreate:
    values: dict[str, Any] = {"title": "Leave policy", "mime": "application/pdf", "bytes": 10}
    values.update(overrides)
    values.setdefault("sha256", SHA)
    return DocumentCreate(**values)


def test_a_valid_registration_is_accepted_and_trimmed() -> None:
    body = document(title="  Leave policy  ")
    assert (body.title, body.sha256) == ("Leave policy", SHA)


@pytest.mark.parametrize(
    "overrides",
    [
        {"sha256": "not base64 at all, but forty-four chars long!"},
        {"sha256": base64.b64encode(b"x" * 31).decode()},
        {"sha256": SHA[:-2]},
        {"mime": "application/x-msdownload"},
        {"mime": "text/html"},
        {"bytes": 0},
        {"bytes": MAX_FILE_BYTES + 1},
        {"title": "   "},
        {"title": "x" * 301},
    ],
    ids=[
        "sha-not-base64",
        "sha-wrong-length",
        "sha-truncated",
        "mime-executable",
        "mime-not-parsed-yet",
        "empty-file",
        "over-25-mb",
        "blank-title",
        "long-title",
    ],
)
def test_a_registration_outside_the_limits_is_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        document(**overrides)


def test_collection_names_are_trimmed_and_visibility_defaults_to_tenant() -> None:
    body = CollectionCreate(name="  Handbook ")
    assert (body.name, body.visibility) == ("Handbook", "tenant")
    with pytest.raises(ValidationError):
        CollectionCreate.model_validate({"name": "Handbook", "visibility": "public"})


async def test_writes_need_documents_write_before_anything_is_touched() -> None:
    reader = Principal(new_id(), new_id(), "custom", frozenset({"documents:read"}))
    # Neither the session nor the store may be used: the permission check comes first.
    session, objects = cast(AsyncSession, None), cast(ObjectStore, None)
    with pytest.raises(Forbidden):
        await service.create_collection(session, reader, CollectionCreate(name="Handbook"))
    with pytest.raises(Forbidden):
        await service.register_document(session, reader, objects, new_id(), document())
    with pytest.raises(Forbidden):
        await service.complete_upload(session, reader, objects, new_id())


async def test_listing_needs_documents_read() -> None:
    nobody = Principal(new_id(), new_id(), "custom", frozenset())
    with pytest.raises(Forbidden):
        await service.list_collections(cast(AsyncSession, None), nobody, limit=10, cursor=None)


async def test_search_needs_documents_read_before_anything_is_touched() -> None:
    nobody = Principal(new_id(), new_id(), "custom", frozenset())
    with pytest.raises(Forbidden):
        await service.search(cast(AsyncSession, None), nobody, "leave", [0.1] * 768)


@pytest.mark.parametrize(
    ("query", "terms"),
    [
        ("Vacation days, 2026?", "vacation | days | 2026"),
        ("leave LEAVE leave", "leave"),
        ("a & !b | c:* <-> (d)", "a | b | c | d"),
        ("snake_case o'neil", "snake | case | o | neil"),
        ("Überstunden à 25 %", "überstunden | à | 25"),
        ("?!", None),
        ("", None),
    ],
)
def test_search_terms_are_plain_words_joined_by_or(query: str, terms: str | None) -> None:
    assert service.search_terms(query) == terms


def test_search_terms_are_capped() -> None:
    terms = service.search_terms(" ".join(f"w{i}" for i in range(100)))
    assert terms is not None
    assert terms.count("|") == 31
