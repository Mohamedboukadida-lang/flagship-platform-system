"""Per-tenant data keys for envelope encryption (M5 slice 1, spec section 11, ADR 0020).

Revision ID: 0012
Revises: 0011

A row holds one tenant's data key wrapped by the key provider (`local` or `kms`), never the
key itself: without the provider's key a row is useless. `key_ref` names the wrapping key
(the KMS key's ARN, or a fingerprint of the local key) so a ciphertext is never offered to
the wrong one. A version per key leaves room for rotation; the highest encrypts.

The application role may read and insert, never update or delete: a replaced or deleted key
would make every secret encrypted under it unreadable. Deleting the tenant deletes its keys,
and with them every secret they protect.
"""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    CREATE TABLE tenant_keys (
      id         uuid PRIMARY KEY,
      tenant_id  uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
      version    integer NOT NULL CHECK (version >= 1),
      provider   text NOT NULL CHECK (provider IN ('local', 'kms')),
      key_ref    text NOT NULL CHECK (key_ref <> '' AND char_length(key_ref) <= 2048),
      wrapped    bytea NOT NULL CHECK (octet_length(wrapped) BETWEEN 16 AND 4096),
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (tenant_id, version)
    )
    """,
    "ALTER TABLE tenant_keys ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE tenant_keys FORCE ROW LEVEL SECURITY",
    "CREATE POLICY tenant_isolation ON tenant_keys "
    "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())",
    "ALTER TABLE tenant_keys OWNER TO lotse_owner",
    "GRANT SELECT, INSERT ON tenant_keys TO lotse_app",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE tenant_keys")
