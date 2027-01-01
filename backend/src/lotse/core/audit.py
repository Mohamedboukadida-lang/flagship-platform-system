"""The audit log (spec sections 5 and 14): who did what to which object, and from where.

Rows are written in the transaction of the change they record, so a change that rolls back
leaves no record and a recorded change cannot be lost. The application role may insert and
read, never update or delete (migration 0013). `detail` holds ids, names and counts, never
secrets.
"""

import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from lotse.core import tracing
from lotse.core.ids import new_id


@dataclass(frozen=True, slots=True)
class Actor:
    """Who acted: a member, from a client address, or a job (no user, no address)."""

    user_id: UUID | None
    ip: str | None = None


async def record(
    session: AsyncSession,
    actor: Actor,
    action: str,
    target_type: str,
    target_id: UUID | str,
    detail: dict[str, Any] | None = None,
) -> UUID:
    """Adds one row for the session's tenant. `action` is `area.verb`, e.g.
    `datasource.connect`; the table's check refuses other shapes."""
    audit_id = new_id()
    await session.execute(
        text(
            "INSERT INTO audit_log "
            "(id, tenant_id, actor_id, action, target_type, target_id, detail, ip, trace_id) "
            "VALUES (:id, app_tenant(), :actor, :action, :target_type, :target_id, "
            "CAST(:detail AS jsonb), CAST(:ip AS inet), :trace_id)"
        ),
        {
            "id": audit_id,
            "actor": actor.user_id,
            "action": action,
            "target_type": target_type,
            "target_id": str(target_id),
            "detail": json.dumps(detail or {}),
            "ip": actor.ip,
            "trace_id": tracing.current_trace_id(),
        },
    )
    return audit_id
