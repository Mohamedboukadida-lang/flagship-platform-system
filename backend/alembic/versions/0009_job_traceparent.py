"""A job continues the trace of the request that enqueued it (M4, spec section 13).

Revision ID: 0009
Revises: 0008

`jobs.traceparent` holds the enqueuer's W3C trace context (ids and flags only), so an
upload and its ingestion are one trace. Expand only: a nullable column, and claim_job
returns it as one more column. A worker of the previous release reads its columns by name
and ignores the new one. The function is dropped and created again because PostgreSQL
cannot change the columns a function returns in place; the body is the one of 0003.
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

UPGRADE = [
    # version 00, 32 hex trace id, 16 hex span id, 2 hex flags: nothing else fits.
    """
    ALTER TABLE jobs ADD COLUMN traceparent text
      CONSTRAINT jobs_traceparent_format
      CHECK (traceparent ~ '^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$')
    """,
    "DROP FUNCTION claim_job(text, double precision)",
    """
    CREATE FUNCTION claim_job(p_worker text, p_lease_seconds double precision)
    RETURNS TABLE (
      id uuid, tenant_id uuid, kind text, payload jsonb, attempts int, max_attempts int,
      traceparent text
    )
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    #variable_conflict use_column
    BEGIN
      -- A lease that ran out on the last attempt most likely killed its worker: running
      -- it again could kill the next one. It stays for inspection.
      UPDATE jobs d
         SET status = 'dead', locked_by = NULL, locked_until = NULL,
             last_error = 'lease expired on the last attempt'
       WHERE d.status = 'running' AND d.locked_until < now()
         AND d.attempts >= d.max_attempts;

      RETURN QUERY
      WITH candidate AS (
        SELECT c.id
          FROM jobs c
         WHERE (c.status = 'queued' AND c.run_after <= now())
            OR (c.status = 'running' AND c.locked_until < now()
                AND c.attempts < c.max_attempts)
         ORDER BY (SELECT count(*) FROM jobs r
                    WHERE r.tenant_id = c.tenant_id AND r.status = 'running'
                      AND r.locked_until >= now()),
                  c.run_after
         LIMIT 1
         FOR UPDATE SKIP LOCKED
      )
      UPDATE jobs j
         SET status = 'running', attempts = j.attempts + 1, locked_by = p_worker,
             locked_until = now() + make_interval(secs => p_lease_seconds)
        FROM candidate
       WHERE j.id = candidate.id
      RETURNING j.id, j.tenant_id, j.kind, j.payload, j.attempts, j.max_attempts, j.traceparent;
    END $$
    """,
    "ALTER FUNCTION claim_job(text, double precision) OWNER TO lotse_owner",
    "REVOKE ALL ON FUNCTION claim_job(text, double precision) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION claim_job(text, double precision) TO lotse_platform",
]

DOWNGRADE = [
    "DROP FUNCTION claim_job(text, double precision)",
    """
    CREATE FUNCTION claim_job(p_worker text, p_lease_seconds double precision)
    RETURNS TABLE (
      id uuid, tenant_id uuid, kind text, payload jsonb, attempts int, max_attempts int
    )
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    #variable_conflict use_column
    BEGIN
      -- A lease that ran out on the last attempt most likely killed its worker: running
      -- it again could kill the next one. It stays for inspection.
      UPDATE jobs d
         SET status = 'dead', locked_by = NULL, locked_until = NULL,
             last_error = 'lease expired on the last attempt'
       WHERE d.status = 'running' AND d.locked_until < now()
         AND d.attempts >= d.max_attempts;

      RETURN QUERY
      WITH candidate AS (
        SELECT c.id
          FROM jobs c
         WHERE (c.status = 'queued' AND c.run_after <= now())
            OR (c.status = 'running' AND c.locked_until < now()
                AND c.attempts < c.max_attempts)
         ORDER BY (SELECT count(*) FROM jobs r
                    WHERE r.tenant_id = c.tenant_id AND r.status = 'running'
                      AND r.locked_until >= now()),
                  c.run_after
         LIMIT 1
         FOR UPDATE SKIP LOCKED
      )
      UPDATE jobs j
         SET status = 'running', attempts = j.attempts + 1, locked_by = p_worker,
             locked_until = now() + make_interval(secs => p_lease_seconds)
        FROM candidate
       WHERE j.id = candidate.id
      RETURNING j.id, j.tenant_id, j.kind, j.payload, j.attempts, j.max_attempts;
    END $$
    """,
    "ALTER FUNCTION claim_job(text, double precision) OWNER TO lotse_owner",
    "REVOKE ALL ON FUNCTION claim_job(text, double precision) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION claim_job(text, double precision) TO lotse_platform",
    "ALTER TABLE jobs DROP COLUMN traceparent",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
