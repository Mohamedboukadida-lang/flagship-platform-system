"""Idempotency-Key handling (spec section 7): a retried POST does its work once.

A key is claimed in Redis with a hash of the request and the id of what the first request
created. A replay with the same request gets that id back and answers from it; the same key
with another request is a conflict. Keys belong to one user in one tenant and live 24 hours.
Redis is disposable: losing it forgets the keys, so a retry after that does the work again.
"""

import hashlib
import json
from typing import Any
from uuid import UUID

from redis.asyncio import Redis

from lotse.core.errors import Conflict

TTL_SECONDS = 86_400
KEY_MIN, KEY_MAX = 8, 128


def request_hash(body: Any) -> str:
    """The same request in any key order hashes the same."""
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


class Idempotency:
    def __init__(self, redis: Redis, *, ttl_seconds: int = TTL_SECONDS) -> None:
        self._redis = redis
        self._ttl = ttl_seconds

    @staticmethod
    def _name(tenant_id: UUID, user_id: UUID, scope: str, key: str) -> str:
        # Hashed: the key is client text, and must not shape the Redis key.
        digest = hashlib.sha256(key.encode()).hexdigest()
        return f"idem:{tenant_id}:{user_id}:{scope}:{digest}"

    async def claim(
        self, tenant_id: UUID, user_id: UUID, scope: str, key: str, body: str, result: UUID
    ) -> UUID:
        """Records `result` for the key and returns it, or returns the first request's result
        when this one is a replay. Raises Conflict if the key was used for another request."""
        name = self._name(tenant_id, user_id, scope, key)
        value = json.dumps({"body": body, "result": str(result)})
        if await self._redis.set(name, value, ex=self._ttl, nx=True):
            return result
        stored = await self._redis.get(name)
        if stored is None:  # expired between the two calls: claim it afresh
            return await self.claim(tenant_id, user_id, scope, key, body, result)
        first = json.loads(stored)
        if first["body"] != body:
            raise Conflict(
                "idempotency key reused with another request",
                public_detail="This Idempotency-Key was already used for a different request",
            )
        return UUID(first["result"])

    async def release(
        self, tenant_id: UUID, user_id: UUID, scope: str, key: str, result: UUID
    ) -> None:
        """Forgets a claim whose work failed, so a retry with the key can do it. Only the
        claim that recorded `result` is removed, never a later one."""
        name = self._name(tenant_id, user_id, scope, key)
        stored = await self._redis.get(name)
        if stored is not None and json.loads(stored)["result"] == str(result):
            await self._redis.delete(name)
