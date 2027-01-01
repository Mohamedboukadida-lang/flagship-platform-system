from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
# A name or an address literal; what it resolves to is checked before any connection.
Host = Annotated[
    str, StringConstraints(min_length=1, max_length=253, pattern=r"^[A-Za-z0-9._:-]+$")
]
# PostgreSQL truncates identifiers at 63 bytes; no control characters.
Identifier = Annotated[
    str, StringConstraints(min_length=1, max_length=63, pattern=r"^[^\x00-\x1f]+$")
]


class DataSourceCreate(BaseModel):
    """A tenant database, reached through the read-only role the role script creates."""

    model_config = ConfigDict(extra="forbid")

    name: Name
    host: Host
    port: int = Field(default=5432, ge=1, le=65535)
    database: Identifier
    user: Identifier
    password: SecretStr = Field(min_length=1, max_length=1000)
    # `require`: encrypted, the server's certificate not verified. `disable`: no TLS.
    tls: Literal["require", "disable"] = "require"


class ColumnOut(BaseModel):
    name: str
    type: str
    nullable: bool


class TableOut(BaseModel):
    schema_name: str = Field(alias="schema")
    name: str
    kind: Literal["table", "view", "foreign"]
    columns: list[ColumnOut]

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)


class DataSourceSummary(BaseModel):
    """A connected source. Where it is and how it logs in are never shown: they exist only
    as ciphertext, and decrypted only inside the source's pool."""

    id: UUID
    name: str
    status: Literal["active", "disabled"]
    table_count: int
    created_at: datetime
    updated_at: datetime


class DataSourceOut(DataSourceSummary):
    tables: list[TableOut]  # what the role could see when the source was connected


class DataSourcePage(BaseModel):
    items: list[DataSourceSummary]
    next_cursor: str | None


class RoleScript(BaseModel):
    script: str
