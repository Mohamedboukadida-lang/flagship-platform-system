# 0007: Background jobs in a Postgres table, not a message broker

Status: accepted, 2026-12-20 (M1 slice 10). Built in slices 3 and 4; this records why.

## Decision

Background work is a row in the `jobs` table (migration `0003`). A request adds its job with `core.jobs.enqueue` in the same transaction as the data the job needs, so both commit or neither does. Workers (`python -m lotse.worker`) claim one job at a time through the `SECURITY DEFINER` function `claim_job`, which uses `FOR UPDATE SKIP LOCKED`.

| Property | How |
| --- | --- |
| Delivery | At least once. A claim is a 5-minute lease that a heartbeat extends; when it runs out, another worker can claim the job. Every handler is idempotent |
| Retries | Backoff of 10 s, 40 s, 160 s and 640 s, capped at 2,400 s, with jitter. `NonRetryable` ends a job as `failed`; exhausted attempts end it as `dead` |
| A worker that crashes the job | A lease that runs out on the last attempt makes the job `dead` instead of handing it to the next worker |
| Fairness | The claim prefers tenants with the fewest running jobs |
| Tenant context | Payloads hold ids only. The handler opens a session bound to the job's tenant, so row-level security applies to everything it reads |
| Waiting | A worker with nothing to claim polls once a second |
| Shutdown | SIGTERM stops claiming and lets running jobs finish |

## Why

- One transaction for data and job. With a broker, a request that commits and then fails to publish loses the job, and one that publishes first can run a job against data that never committed. Fixing that needs an outbox table and a relay, which is this table plus another moving part.
- PostgreSQL is already the only source of truth and is backed up. A broker would be one more stateful service on a 4 GiB node (ADR 0004), with its own persistence, credentials and monitoring.
- The load is small: uploads, a nightly job or two, agent steps in M6. `SKIP LOCKED` handles many claims a second, far above that.
- Jobs are rows, so their state is visible with SQL, inside the same isolation and audit rules as everything else, and the isolation tests cover them.

## Alternatives

- Redis queue (RQ, arq, Celery with Redis): Redis is disposable here (AGENTS.md); jobs would not survive its loss, and the transaction problem above remains.
- RabbitMQ or SQS: durable and well understood, but the same dual-write problem, another service or a cloud dependency for local development and CI, and SQS ties the demo to AWS.
- A Postgres queue library (procrastinate, pgmq): the same idea; a few hundred lines of our own SQL were smaller than adapting one to row-level security and per-tenant sessions.

## Consequences

- Polling costs one cheap query a second per idle worker. `LISTEN`/`NOTIFY` can replace it if that ever matters.
- Done jobs are never deleted yet. The table grows with uploads; add a cleanup job when it is large enough to matter.
- `dead` jobs need the alert from spec section 13 (M4).
- Throughput is bounded by one database. Beyond that the path is a broker with an outbox table, not a bigger table.
