"""Job queue: the jobs table and the functions the worker claims and settles jobs with.

Revision ID: 0003
Revises: 0002

The API enqueues inside its own tenant transaction, so a job exists only if the data it
refers to was committed. lotse_app may only insert, and row-level security pins the job to
the session's tenant. The worker needs jobs of every tenant: it gets them only through the
SECURITY DEFINER functions below, granted to lotse_platform (ADR 0002).

Every settling function takes the worker id and changes nothing unless that worker still
holds the job. A worker whose lease expired and was taken over cannot complete or fail it.
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

OUTCOME = "uuid, text, text, double precision, boolean"

# One statement per entry: the asyncpg driver prepares statements one at a time.
UPGRADE = [
    """
    CREATE TABLE jobs (
      id           uuid PRIMARY KEY,
      tenant_id    uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
      kind         text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]{0,63}$'),
      -- Ids only, never content (spec section 8). The size cap makes that hard to forget.
      payload      jsonb NOT NULL DEFAULT '{}'
                   CHECK (jsonb_typeof(payload) = 'object' AND octet_length(payload::text) <= 2048),
      status       text NOT NULL DEFAULT 'queued'
                   CHECK (status IN ('queued', 'running', 'done', 'failed', 'dead')),
      run_after    timestamptz NOT NULL DEFAULT now(),
      attempts     int NOT NULL DEFAULT 0 CHECK (attempts >= 0),
      max_attempts int NOT NULL DEFAULT 5 CHECK (max_attempts > 0),
      locked_by    text,
      locked_until timestamptz,
      last_error   text,
      created_at   timestamptz NOT NULL DEFAULT now(),
      CHECK ((status = 'running') = (locked_by IS NOT NULL AND locked_until IS NOT NULL))
    )
    """,
    "CREATE INDEX jobs_claim ON jobs (run_after) WHERE status = 'queued'",
    "CREATE INDEX jobs_running ON jobs (tenant_id, locked_until) WHERE status = 'running'",
    "ALTER TABLE jobs ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE jobs FORCE ROW LEVEL SECURITY",
    """
    CREATE POLICY tenant_isolation ON jobs
      USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())
    """,
    # FORCE applies to the owner too. The owner is NOLOGIN and only ever runs as the
    # executing role of the functions below, which work across tenants by design.
    "CREATE POLICY platform_queue ON jobs TO lotse_owner USING (true) WITH CHECK (true)",
    "ALTER TABLE jobs OWNER TO lotse_owner",
    "GRANT INSERT ON jobs TO lotse_app",
    # Claim one job: queued and due, or running with an expired lease. Tenants with fewer
    # running jobs go first, so one tenant's large batch cannot starve the others.
    """
    CREATE FUNCTION claim_job(p_worker text, p_lease_seconds double precision)
    RETURNS TABLE (
      id uuid, tenant_id uuid, kind text, payload jsonb, attempts int, max_attempts int
    )
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    #variable_conflict use_column
    BEGIN
      -- A lease that ran out on the last attempt most likely killed its worker: running it
      -- again could kill the next one. It stays for inspection.
      UPDATE jobs d
         SET status = 'dead', locked_by = NULL, locked_until = NULL,
             last_error = 'lease expired on the last attempt'
       WHERE d.status = 'running' AND d.locked_until < now() AND d.attempts >= d.max_attempts;

      RETURN QUERY
      WITH candidate AS (
        SELECT c.id
          FROM jobs c
         WHERE (c.status = 'queued' AND c.run_after <= now())
            OR (c.status = 'running' AND c.locked_until < now() AND c.attempts < c.max_attempts)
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
    """
    CREATE FUNCTION extend_job_lease(p_id uuid, p_worker text, p_lease_seconds double precision)
    RETURNS boolean
    LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      WITH extended AS (
        UPDATE jobs SET locked_until = now() + make_interval(secs => p_lease_seconds)
         WHERE id = p_id AND status = 'running' AND locked_by = p_worker
        RETURNING 1
      )
      SELECT EXISTS (SELECT 1 FROM extended)
    $$
    """,
    """
    CREATE FUNCTION complete_job(p_id uuid, p_worker text)
    RETURNS boolean
    LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      WITH completed AS (
        UPDATE jobs SET status = 'done', locked_by = NULL, locked_until = NULL
         WHERE id = p_id AND status = 'running' AND locked_by = p_worker
        RETURNING 1
      )
      SELECT EXISTS (SELECT 1 FROM completed)
    $$
    """,
    # Returns the job's new status, or NULL when this worker no longer holds it.
    # Not retryable: 'failed' (the input is bad, no alert). Out of attempts: 'dead' (alert).
    """
    CREATE FUNCTION fail_job(
      p_id uuid, p_worker text, p_error text, p_retry_in_seconds double precision,
      p_retryable boolean
    ) RETURNS text
    LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      UPDATE jobs SET
        status = CASE WHEN NOT p_retryable THEN 'failed'
                      WHEN attempts >= max_attempts THEN 'dead'
                      ELSE 'queued' END,
        run_after = CASE WHEN p_retryable AND attempts < max_attempts
                         THEN now() + make_interval(secs => p_retry_in_seconds)
                         ELSE run_after END,
        last_error = left(p_error, 2000),
        locked_by = NULL,
        locked_until = NULL
      WHERE id = p_id AND status = 'running' AND locked_by = p_worker
      RETURNING status
    $$
    """,
    "ALTER FUNCTION claim_job(text, double precision) OWNER TO lotse_owner",
    "ALTER FUNCTION extend_job_lease(uuid, text, double precision) OWNER TO lotse_owner",
    "ALTER FUNCTION complete_job(uuid, text) OWNER TO lotse_owner",
    f"ALTER FUNCTION fail_job({OUTCOME}) OWNER TO lotse_owner",
    "REVOKE ALL ON FUNCTION claim_job(text, double precision) FROM PUBLIC",
    "REVOKE ALL ON FUNCTION extend_job_lease(uuid, text, double precision) FROM PUBLIC",
    "REVOKE ALL ON FUNCTION complete_job(uuid, text) FROM PUBLIC",
    f"REVOKE ALL ON FUNCTION fail_job({OUTCOME}) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION claim_job(text, double precision) TO lotse_platform",
    "GRANT EXECUTE ON FUNCTION extend_job_lease(uuid, text, double precision) TO lotse_platform",
    "GRANT EXECUTE ON FUNCTION complete_job(uuid, text) TO lotse_platform",
    f"GRANT EXECUTE ON FUNCTION fail_job({OUTCOME}) TO lotse_platform",
]

DOWNGRADE = [
    f"DROP FUNCTION fail_job({OUTCOME})",
    "DROP FUNCTION complete_job(uuid, text)",
    "DROP FUNCTION extend_job_lease(uuid, text, double precision)",
    "DROP FUNCTION claim_job(text, double precision)",
    "DROP TABLE jobs",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
