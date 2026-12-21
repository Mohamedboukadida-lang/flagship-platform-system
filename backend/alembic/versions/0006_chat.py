"""Chat: threads, messages, citations, and the model-call ledger, all tenant-isolated.

Revision ID: 0006
Revises: 0005

As in 0002, every child references its parent together with `tenant_id`, so no row can point
at another tenant's row. Threads are private to their user; the chat service filters on
`user_id`, the way collections are filtered by `collection_access` (ADR 0006).

History is append-only: the application role may insert and read messages, citations and
ledger rows, but not change or delete them. Deleting a thread, a document, a membership or a
tenant removes them through the foreign keys.
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

TABLES = ["threads", "messages", "citations", "llm_calls"]

# What lotse_app may do with each table.
GRANTS = {
    "threads": "SELECT, INSERT, UPDATE, DELETE",  # rename, delete
    "messages": "SELECT, INSERT",
    "citations": "SELECT, INSERT",
    "llm_calls": "SELECT, INSERT",
}

# One statement per entry: the asyncpg driver prepares statements one at a time.
UPGRADE = [
    # Referencing the membership: a thread belongs to a member of its tenant, and ending the
    # membership deletes the member's private conversations.
    """
    CREATE TABLE threads (
      id         uuid PRIMARY KEY,
      tenant_id  uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
      user_id    uuid NOT NULL,
      title      text NOT NULL DEFAULT '' CHECK (char_length(title) <= 200),
      created_at timestamptz NOT NULL DEFAULT now(),
      updated_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (tenant_id, id),
      FOREIGN KEY (tenant_id, user_id)
        REFERENCES memberships (tenant_id, user_id) ON DELETE CASCADE
    )
    """,
    # A user's threads, most recently active first.
    "CREATE INDEX threads_tenant_user_updated ON threads (tenant_id, user_id, updated_at DESC)",
    """
    CREATE TABLE messages (
      id         uuid PRIMARY KEY,
      tenant_id  uuid NOT NULL,
      thread_id  uuid NOT NULL,
      role       text NOT NULL CHECK (role IN ('user', 'assistant')),
      content    text NOT NULL CHECK (content <> '' AND char_length(content) <= 32000),
      meta       jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(meta) = 'object'),
      trace_id   text CHECK (trace_id ~ '^[0-9a-f]{32}$'),
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (tenant_id, id),
      FOREIGN KEY (tenant_id, thread_id) REFERENCES threads (tenant_id, id) ON DELETE CASCADE
    )
    """,
    # History in order: ids are UUIDv7.
    "CREATE INDEX messages_tenant_thread ON messages (tenant_id, thread_id, id)",
    # A citation names the chunk without a foreign key to it: re-ingesting a document deletes
    # the old version's chunks, and history must survive that. The document and collection
    # are kept so that reading history can check collection_access again, and so that
    # deleting the document deletes its citations.
    """
    CREATE TABLE citations (
      tenant_id     uuid NOT NULL,
      message_id    uuid NOT NULL,
      sentence_idx  smallint NOT NULL CHECK (sentence_idx >= 0),
      chunk_id      uuid NOT NULL,
      document_id   uuid NOT NULL,
      collection_id uuid NOT NULL,
      version       int  NOT NULL CHECK (version > 0),
      PRIMARY KEY (message_id, sentence_idx, chunk_id),
      FOREIGN KEY (tenant_id, message_id) REFERENCES messages (tenant_id, id) ON DELETE CASCADE,
      FOREIGN KEY (tenant_id, collection_id, document_id)
        REFERENCES documents (tenant_id, collection_id, id) ON DELETE CASCADE ON UPDATE CASCADE
    )
    """,
    "CREATE INDEX citations_tenant_document ON citations (tenant_id, document_id)",
    # The usage ledger: the truth for budgets and dashboards (spec section 9). No foreign key
    # to users, so spend survives a user's removal. Never holds prompts or answers.
    """
    CREATE TABLE llm_calls (
      id            uuid PRIMARY KEY,
      tenant_id     uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
      user_id       uuid,
      purpose       text NOT NULL CHECK (purpose ~ '^[a-z_]+(\\.[a-z_]+)*$'
                                         AND char_length(purpose) <= 64),
      tier          text NOT NULL
                    CHECK (tier IN ('local', 'cheap', 'strong', 'judge', 'embed', 'cache')),
      model         text NOT NULL CHECK (model <> '' AND char_length(model) <= 200),
      input_tokens  int  NOT NULL CHECK (input_tokens >= 0),
      output_tokens int  NOT NULL CHECK (output_tokens >= 0),
      cost_usd      numeric(12, 6) NOT NULL CHECK (cost_usd >= 0),
      cache_tier    text CHECK (cache_tier IN ('exact', 'semantic')),
      prompt_hash   text CHECK (prompt_hash ~ '^[0-9a-f]{64}$'),
      latency_ms    int  NOT NULL CHECK (latency_ms >= 0),
      trace_id      text CHECK (trace_id ~ '^[0-9a-f]{32}$'),
      created_at    timestamptz NOT NULL DEFAULT now(),
      CHECK ((tier = 'cache') = (cache_tier IS NOT NULL))
    )
    """,
    # Spend per tenant and day, and the hourly reconciliation (M7).
    "CREATE INDEX llm_calls_tenant_created ON llm_calls (tenant_id, created_at)",
]

for _table in TABLES:
    UPGRADE += [
        f"ALTER TABLE {_table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {_table} FORCE ROW LEVEL SECURITY",
        f"CREATE POLICY tenant_isolation ON {_table} "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())",
        f"ALTER TABLE {_table} OWNER TO lotse_owner",
        f"GRANT {GRANTS[_table]} ON {_table} TO lotse_app",
    ]

DOWNGRADE = [f"DROP TABLE {table}" for table in reversed(TABLES)]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
