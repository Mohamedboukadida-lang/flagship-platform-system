"""Candidate test cases promoted from failed traces (M4 slice 5, spec section 13).

Revision ID: 0011
Revises: 0010

A candidate copies what a golden-set line needs while the trace and its sources still exist:
the question and the passages the answer cited. Spans expire after 7 days and re-ingesting
a document deletes its old chunks, so nothing here points at them. A candidate holds a real
tenant's content, so it stays in the database; only the synthetic demo tenants' candidates
are exported to the repository (`python -m lotse.evals.candidates`).

One candidate per trace. The application role may read and insert, never update or delete;
deleting the tenant deletes its candidates, and removing the member who promoted one keeps
the candidate without its author.
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    CREATE TABLE eval_candidates (
      id           uuid PRIMARY KEY,
      tenant_id    uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
      trace_id     text NOT NULL CHECK (trace_id ~ '^[0-9a-f]{32}$'),
      failure_code text NOT NULL CHECK (failure_code ~ '^[A-Z][A-Z_]{0,39}$'),
      question     text NOT NULL CHECK (question <> '' AND char_length(question) <= 8000),
      passages     jsonb NOT NULL DEFAULT '[]'
                   CHECK (jsonb_typeof(passages) = 'array'
                          AND octet_length(passages::text) <= 262144),
      note         text NOT NULL DEFAULT '' CHECK (char_length(note) <= 2000),
      created_by   uuid,
      created_at   timestamptz NOT NULL DEFAULT now(),
      UNIQUE (tenant_id, trace_id),
      FOREIGN KEY (tenant_id, created_by)
        REFERENCES memberships (tenant_id, user_id) ON DELETE SET NULL (created_by)
    )
    """,
    # The export, oldest first.
    "CREATE INDEX eval_candidates_tenant_created ON eval_candidates (tenant_id, created_at)",
    "ALTER TABLE eval_candidates ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE eval_candidates FORCE ROW LEVEL SECURITY",
    "CREATE POLICY tenant_isolation ON eval_candidates "
    "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())",
    "ALTER TABLE eval_candidates OWNER TO lotse_owner",
    "GRANT SELECT, INSERT ON eval_candidates TO lotse_app",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE eval_candidates")
