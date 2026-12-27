"""The trace store: finished spans, per tenant (M4, spec section 13, ADR 0017).

Revision ID: 0010
Revises: 0009

One row per span of a tenant's trace. A span carries ids, counts, names and codes only: the
writer keeps an allowlist of attributes (`core/traces.py`), and the size checks below make a
mistake there fail loudly instead of filling the table.

The application role may read and insert, never update or delete. Spans older than the
retention period are removed by prune_spans, a SECURITY DEFINER function run by the daily
retention job as lotse_platform (ADR 0002); it reaches every tenant's rows through read and
delete policies for the NOLOGIN owner only.
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    CREATE TABLE spans (
      tenant_id      uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
      trace_id       text NOT NULL CHECK (trace_id ~ '^[0-9a-f]{32}$'),
      span_id        text NOT NULL CHECK (span_id ~ '^[0-9a-f]{16}$'),
      parent_span_id text CHECK (parent_span_id ~ '^[0-9a-f]{16}$'),
      name           text NOT NULL CHECK (name <> '' AND char_length(name) <= 200),
      kind           text NOT NULL
                     CHECK (kind IN ('internal', 'server', 'client', 'producer', 'consumer')),
      started_at     timestamptz NOT NULL,
      duration_ms    double precision NOT NULL CHECK (duration_ms >= 0),
      status         text NOT NULL CHECK (status IN ('unset', 'ok', 'error')),
      failure_code   text CHECK (failure_code ~ '^[a-z][a-z0-9_]{0,63}$'),
      attributes     jsonb NOT NULL DEFAULT '{}'
                     CHECK (jsonb_typeof(attributes) = 'object'
                            AND octet_length(attributes::text) <= 8192),
      events         jsonb NOT NULL DEFAULT '[]'
                     CHECK (jsonb_typeof(events) = 'array' AND octet_length(events::text) <= 8192),
      PRIMARY KEY (tenant_id, trace_id, span_id)
    )
    """,
    # The trace list, newest first (M4 slice 4), and the retention delete across tenants.
    "CREATE INDEX spans_tenant_started ON spans (tenant_id, started_at DESC)",
    "CREATE INDEX spans_started ON spans (started_at)",
    "ALTER TABLE spans ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE spans FORCE ROW LEVEL SECURITY",
    "CREATE POLICY tenant_isolation ON spans "
    "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())",
    # FORCE applies to the owner too. prune_spans deletes by age, and a DELETE that filters
    # on a column also needs a SELECT policy; nothing else of the owner's is allowed.
    "CREATE POLICY platform_retention_read ON spans FOR SELECT TO lotse_owner USING (true)",
    "CREATE POLICY platform_retention ON spans FOR DELETE TO lotse_owner USING (true)",
    "ALTER TABLE spans OWNER TO lotse_owner",
    "GRANT SELECT, INSERT ON spans TO lotse_app",
    # Deletes the spans of traces that started before p_before; returns how many.
    """
    CREATE FUNCTION prune_spans(p_before timestamptz) RETURNS bigint
    LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      WITH deleted AS (DELETE FROM spans WHERE started_at < p_before RETURNING 1)
      SELECT count(*) FROM deleted
    $$
    """,
    "ALTER FUNCTION prune_spans(timestamptz) OWNER TO lotse_owner",
    "REVOKE ALL ON FUNCTION prune_spans(timestamptz) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION prune_spans(timestamptz) TO lotse_platform",
]

DOWNGRADE = [
    "DROP FUNCTION prune_spans(timestamptz)",
    "DROP TABLE spans",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
