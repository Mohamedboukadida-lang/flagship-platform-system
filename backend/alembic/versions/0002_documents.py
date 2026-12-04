"""Documents: collections, grants, documents, versions and chunks, all tenant-isolated.

Revision ID: 0002
Revises: 0001

Every child table references its parent together with `tenant_id`, so a row can never point
at another tenant's row: foreign key checks bypass row-level security, and a plain
`REFERENCES collections(id)` would accept a guessed id from another tenant.
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TABLES = ["collections", "collection_grants", "documents", "document_versions", "chunks"]

# One statement per entry: the asyncpg driver prepares statements one at a time.
UPGRADE = [
    # pgvector is not a trusted extension; migrations run as the admin role.
    "CREATE EXTENSION IF NOT EXISTS vector",
    """
    CREATE TABLE collections (
      id         uuid PRIMARY KEY,
      tenant_id  uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
      name       text NOT NULL CHECK (name <> ''),
      visibility text NOT NULL DEFAULT 'tenant' CHECK (visibility IN ('tenant', 'restricted')),
      created_by uuid NOT NULL REFERENCES users(id),
      created_at timestamptz NOT NULL DEFAULT now(),
      updated_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (tenant_id, id),
      UNIQUE (tenant_id, name)
    )
    """,
    # Who may read or write a restricted collection. Referencing the membership means a grant
    # exists only for a member of the same tenant and disappears when the membership does.
    """
    CREATE TABLE collection_grants (
      tenant_id     uuid NOT NULL,
      collection_id uuid NOT NULL,
      user_id       uuid NOT NULL,
      can_write     boolean NOT NULL DEFAULT false,
      created_at    timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (collection_id, user_id),
      FOREIGN KEY (tenant_id, collection_id)
        REFERENCES collections (tenant_id, id) ON DELETE CASCADE,
      FOREIGN KEY (tenant_id, user_id)
        REFERENCES memberships (tenant_id, user_id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX collection_grants_tenant_user ON collection_grants (tenant_id, user_id)",
    "CREATE INDEX collection_grants_tenant_collection "
    "ON collection_grants (tenant_id, collection_id)",
    """
    CREATE TABLE documents (
      id              uuid PRIMARY KEY,
      tenant_id       uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
      collection_id   uuid NOT NULL,
      title           text NOT NULL CHECK (title <> ''),
      status          text NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'processing', 'ready', 'failed', 'deleted')),
      current_version int  NOT NULL DEFAULT 0 CHECK (current_version >= 0),
      created_by      uuid NOT NULL REFERENCES users(id),
      created_at      timestamptz NOT NULL DEFAULT now(),
      updated_at      timestamptz NOT NULL DEFAULT now(),
      UNIQUE (tenant_id, id),
      -- Lists a collection's documents in creation order (UUIDv7), and lets chunks prove
      -- that their collection is their document's collection.
      UNIQUE (tenant_id, collection_id, id),
      FOREIGN KEY (tenant_id, collection_id)
        REFERENCES collections (tenant_id, id) ON DELETE CASCADE
    )
    """,
    # One row per upload. The key must sit under the tenant's prefix, the same rule
    # core/storage.py enforces, so a row cannot name another tenant's object.
    """
    CREATE TABLE document_versions (
      id          uuid PRIMARY KEY,
      tenant_id   uuid NOT NULL,
      document_id uuid NOT NULL,
      version     int  NOT NULL CHECK (version > 0),
      s3_key      text NOT NULL UNIQUE,
      sha256      bytea NOT NULL CHECK (octet_length(sha256) = 32),
      bytes       bigint NOT NULL CHECK (bytes > 0),
      mime        text NOT NULL CHECK (mime <> ''),
      created_by  uuid NOT NULL REFERENCES users(id),
      created_at  timestamptz NOT NULL DEFAULT now(),
      UNIQUE (tenant_id, document_id, version),
      CONSTRAINT s3_key_in_tenant_prefix
        CHECK (starts_with(s3_key, 'tenants/' || tenant_id::text || '/')),
      FOREIGN KEY (tenant_id, document_id)
        REFERENCES documents (tenant_id, id) ON DELETE CASCADE
    )
    """,
    # Vectors and keywords in one table (spec section 5). 768 dimensions: nomic-embed-text.
    # Changing the model means a new column or table and re-embedding every document.
    """
    CREATE TABLE chunks (
      id            uuid PRIMARY KEY,
      tenant_id     uuid NOT NULL,
      document_id   uuid NOT NULL,
      collection_id uuid NOT NULL,
      version       int  NOT NULL,
      ordinal       int  NOT NULL CHECK (ordinal >= 0),
      heading_path  text NOT NULL DEFAULT '',
      content       text NOT NULL CHECK (content <> ''),
      token_count   int  NOT NULL CHECK (token_count > 0),
      content_hash  bytea NOT NULL CHECK (octet_length(content_hash) = 32),
      embedding     vector(768) NOT NULL,
      tsv           tsvector GENERATED ALWAYS AS
                    (to_tsvector('simple'::regconfig, heading_path || ' ' || content)) STORED,
      UNIQUE (tenant_id, document_id, version, ordinal),
      FOREIGN KEY (tenant_id, document_id, version)
        REFERENCES document_versions (tenant_id, document_id, version) ON DELETE CASCADE,
      FOREIGN KEY (tenant_id, collection_id, document_id)
        REFERENCES documents (tenant_id, collection_id, id) ON DELETE CASCADE ON UPDATE CASCADE
    )
    """,
    "CREATE INDEX chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops)",
    "CREATE INDEX chunks_tsv_gin ON chunks USING gin (tsv)",
    # Retrieval filters by collection; the same index serves the cascade from documents.
    "CREATE INDEX chunks_tenant_collection ON chunks (tenant_id, collection_id, document_id)",
]

for _table in TABLES:
    UPGRADE += [
        f"ALTER TABLE {_table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {_table} FORCE ROW LEVEL SECURITY",
        f"CREATE POLICY tenant_isolation ON {_table} "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())",
        f"ALTER TABLE {_table} OWNER TO lotse_owner",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_table} TO lotse_app",
    ]

# The extension stays: dropping it would fail if anything else in the database uses it.
DOWNGRADE = [f"DROP TABLE {table}" for table in reversed(TABLES)]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
