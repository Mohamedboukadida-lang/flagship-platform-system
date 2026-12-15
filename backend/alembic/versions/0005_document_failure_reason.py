"""Why a document failed to ingest (spec section 8, failure handling).

Revision ID: 0005
Revises: 0004

A corrupt, encrypted or unsupported file ends as status `failed` with a reason the uploader
can read. The reason is written by the ingest handler and never quotes file content.
Expand only: a nullable column, so running code is unaffected.
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    ALTER TABLE documents ADD COLUMN failure_reason text
      CONSTRAINT documents_failure_reason_length CHECK (char_length(failure_reason) <= 500)
    """,
]

DOWNGRADE = ["ALTER TABLE documents DROP COLUMN failure_reason"]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
