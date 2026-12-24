"""Feedback on answers: thumbs up or down with an optional comment, tenant-isolated.

Revision ID: 0007
Revises: 0006

One row per user and message; giving feedback again replaces it, so the application role may
update but not delete. As in 0006, the message and the member are referenced together with
`tenant_id`, so a row cannot point into another tenant, and deleting the message, the thread
or the membership deletes the feedback (spec section 14: erasure of a user).
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    CREATE TABLE feedback (
      tenant_id  uuid NOT NULL,
      message_id uuid NOT NULL,
      user_id    uuid NOT NULL,
      rating     text NOT NULL CHECK (rating IN ('up', 'down')),
      comment    text NOT NULL DEFAULT '' CHECK (char_length(comment) <= 2000),
      created_at timestamptz NOT NULL DEFAULT now(),
      updated_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (message_id, user_id),
      FOREIGN KEY (tenant_id, message_id) REFERENCES messages (tenant_id, id) ON DELETE CASCADE,
      FOREIGN KEY (tenant_id, user_id)
        REFERENCES memberships (tenant_id, user_id) ON DELETE CASCADE
    )
    """,
    # Negative feedback per tenant over time: the source of WRONG_ANSWER cases (M4).
    "CREATE INDEX feedback_tenant_rating_updated ON feedback (tenant_id, rating, updated_at)",
    "ALTER TABLE feedback ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE feedback FORCE ROW LEVEL SECURITY",
    "CREATE POLICY tenant_isolation ON feedback "
    "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())",
    "ALTER TABLE feedback OWNER TO lotse_owner",
    "GRANT SELECT, INSERT, UPDATE ON feedback TO lotse_app",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE feedback")
