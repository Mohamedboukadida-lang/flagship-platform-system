"""Data sources, verified SQL examples and the audit log (M5 slice 2, spec sections 5 and 11).

Revision ID: 0013
Revises: 0012

A data source is a tenant's PostgreSQL database, reached through a read-only role. Its
connection string is stored only as ciphertext from `core/crypto.py` (ADR 0020). The
reflected schema, the admin's descriptions and the allowlist (table name to column names)
are JSON objects with size caps; the validator reads the allowlist (slice 5).

An SQL example is a verified question and its SQL for one source, embedded with the chunks'
model for few-shot retrieval (spec section 11, generation flow step 2). It goes with its
source.

The audit log records security-relevant actions. The application role may read and insert,
never update or delete. Two changes from the spec's sketch: the id is a UUIDv7 from the
application like every other key (ids reveal no counts), and the tenant is a foreign key
with ON DELETE CASCADE, because `detail` will hold a tenant's questions and SQL and goes
with the tenant. `actor_id` is kept without a foreign key, so removing a member leaves the
record as it was.
"""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

TABLES = {
    "data_sources": "SELECT, INSERT, UPDATE, DELETE",
    "sql_examples": "SELECT, INSERT, UPDATE, DELETE",
    "audit_log": "SELECT, INSERT",
}

UPGRADE = [
    """
    CREATE TABLE data_sources (
      id               uuid PRIMARY KEY,
      tenant_id        uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
      name             text NOT NULL CHECK (name <> '' AND char_length(name) <= 200),
      status           text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
      dsn_ciphertext   bytea NOT NULL CHECK (octet_length(dsn_ciphertext) BETWEEN 30 AND 8192),
      reflected_schema jsonb NOT NULL DEFAULT '{}'
                       CHECK (jsonb_typeof(reflected_schema) = 'object'
                              AND octet_length(reflected_schema::text) <= 1048576),
      schema_docs      jsonb NOT NULL DEFAULT '{}'
                       CHECK (jsonb_typeof(schema_docs) = 'object'
                              AND octet_length(schema_docs::text) <= 1048576),
      allowlist        jsonb NOT NULL DEFAULT '{}'
                       CHECK (jsonb_typeof(allowlist) = 'object'
                              AND octet_length(allowlist::text) <= 262144),
      created_by       uuid,
      created_at       timestamptz NOT NULL DEFAULT now(),
      updated_at       timestamptz NOT NULL DEFAULT now(),
      UNIQUE (tenant_id, id),
      UNIQUE (tenant_id, name),
      FOREIGN KEY (tenant_id, created_by)
        REFERENCES memberships (tenant_id, user_id) ON DELETE SET NULL (created_by)
    )
    """,
    """
    CREATE TABLE sql_examples (
      id             uuid PRIMARY KEY,
      tenant_id      uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
      data_source_id uuid NOT NULL,
      question       text NOT NULL CHECK (question <> '' AND char_length(question) <= 2000),
      sql            text NOT NULL CHECK (sql <> '' AND char_length(sql) <= 20000),
      embedding      vector(768) NOT NULL,
      created_by     uuid,
      created_at     timestamptz NOT NULL DEFAULT now(),
      UNIQUE (tenant_id, data_source_id, question),
      FOREIGN KEY (tenant_id, data_source_id)
        REFERENCES data_sources (tenant_id, id) ON DELETE CASCADE,
      FOREIGN KEY (tenant_id, created_by)
        REFERENCES memberships (tenant_id, user_id) ON DELETE SET NULL (created_by)
    )
    """,
    """
    CREATE TABLE audit_log (
      id          uuid PRIMARY KEY,
      tenant_id   uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
      actor_id    uuid,
      action      text NOT NULL CHECK (action ~ '^[a-z][a-z_]{0,39}(\\.[a-z][a-z_]{0,39}){1,3}$'),
      target_type text NOT NULL CHECK (target_type ~ '^[a-z][a-z_]{0,39}$'),
      target_id   text NOT NULL CHECK (target_id <> '' AND char_length(target_id) <= 200),
      detail      jsonb NOT NULL DEFAULT '{}'
                  CHECK (jsonb_typeof(detail) = 'object'
                         AND octet_length(detail::text) <= 65536),
      ip          inet,
      trace_id    text CHECK (trace_id ~ '^[0-9a-f]{32}$'),
      at          timestamptz NOT NULL DEFAULT now()
    )
    """,
    # The unique constraint on (tenant_id, data_source_id, question) serves the few-shot
    # lookup by source; the audit log is read newest first.
    "CREATE INDEX audit_log_tenant_at ON audit_log (tenant_id, at DESC)",
]
for _table, _grants in TABLES.items():
    UPGRADE += [
        f"ALTER TABLE {_table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {_table} FORCE ROW LEVEL SECURITY",
        f"CREATE POLICY tenant_isolation ON {_table} "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())",
        f"ALTER TABLE {_table} OWNER TO lotse_owner",
        f"GRANT {_grants} ON {_table} TO lotse_app",
    ]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE audit_log, sql_examples, data_sources")
