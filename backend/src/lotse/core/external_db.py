"""Connections to tenant databases (M5 slice 3, spec section 11).

The only module besides `core/db.py` that imports the database driver. `core/db.py` reaches
the platform's own database; this module reaches databases that tenants connect, and treats
their addresses as hostile input:

- A host is resolved once. Every address it resolves to must pass the guard, or the host is
  refused: an address must be global and not multicast, after unwrapping the IPv6 forms that
  carry an IPv4 address (mapped, 6to4, Teredo, NAT64). That refuses loopback, private,
  link-local (the cloud metadata address among them), carrier-grade NAT, unique-local,
  reserved and documentation ranges. Networks the deployment allows pass anyway.
- The connection goes to the address that was checked, never to the name, so a second
  lookup cannot answer differently. A pool keeps that address for its whole life.
- Driver errors become this module's own, carrying a sqlstate or a fixed reason, never the
  driver's text, which can hold values, names or the server's words.

A `Target` holds the password; it is never logged or shown (`repr` leaves it out), and it
lives decrypted only inside the pool made from it.
"""

import asyncio
import ipaddress
import json
import socket
import ssl
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

import asyncpg

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
Tls = Literal["require", "disable"]

_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")  # global by IANA, but reaches any IPv4 address
_TARGET_FORMAT = 1
APPLICATION_NAME = "lotse"


class ExternalDBError(Exception):
    """Base of this module's errors. Messages carry no driver text, values or secrets."""


class AddressRefused(ExternalDBError):
    def __init__(self, reason: Literal["address_not_allowed", "host_not_found"]) -> None:
        super().__init__(reason)
        self.reason = reason


class ConnectFailed(ExternalDBError):
    def __init__(self, reason: Literal["unreachable", "login_failed"], cause: str) -> None:
        super().__init__(f"{reason} ({cause})")
        self.reason = reason


class QueryFailed(ExternalDBError):
    def __init__(self, sqlstate: str | None, cause: str) -> None:
        super().__init__(f"sqlstate={sqlstate} ({cause})")
        self.sqlstate = sqlstate


@dataclass(frozen=True)
class Target:
    """Where a tenant database is and how to log in."""

    host: str
    port: int
    database: str
    user: str
    password: str = field(repr=False)
    tls: Tls = "require"

    def to_bytes(self) -> bytes:
        """The plaintext that is encrypted into `data_sources.dsn_ciphertext`."""
        values = {
            "format": _TARGET_FORMAT,
            "host": self.host,
            "port": self.port,
            "database": self.database,
            "user": self.user,
            "password": self.password,
            "tls": self.tls,
        }
        return json.dumps(values, separators=(",", ":")).encode()

    @classmethod
    def from_bytes(cls, data: bytes) -> "Target":
        values = json.loads(data)
        if values.pop("format", None) != _TARGET_FORMAT:
            raise ValueError("unknown target format")
        return cls(**values)


# --- The address guard ------------------------------------------------------------------


def _views(address: IPAddress) -> list[IPAddress]:
    """The address, and every IPv4 address it carries and could route to."""
    if isinstance(address, ipaddress.IPv4Address):
        return [address]
    if address.ipv4_mapped is not None:  # the same endpoint as the IPv4 address
        return [address.ipv4_mapped]
    views: list[IPAddress] = [address]
    if address.sixtofour is not None:
        views.append(address.sixtofour)
    if address.teredo is not None:
        views.extend(address.teredo)
    if address in _NAT64:
        views.append(ipaddress.IPv4Address(int(address) & 0xFFFF_FFFF))
    return views


def _passes(address: IPAddress, allowed: Sequence[IPNetwork]) -> bool:
    if any(address.version == net.version and address in net for net in allowed):
        return True
    return address.is_global and not address.is_multicast


def address_allowed(address: IPAddress, allowed: Sequence[IPNetwork]) -> bool:
    return all(_passes(view, allowed) for view in _views(address))


async def _getaddrinfo(host: str, port: int) -> list[str]:
    """The addresses a host resolves to, in the resolver's order. Replaced in tests."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    return [str(info[4][0]) for info in infos]


async def resolve(host: str, port: int, allowed: Sequence[IPNetwork]) -> IPAddress:
    """Resolves `host` once and returns the address to connect to. Raises AddressRefused
    when the name does not resolve or any of its addresses fails the guard: a name with one
    good and one bad answer is refused, since the choice between them is not ours."""
    try:
        answers = await _getaddrinfo(host, port)
    except (socket.gaierror, UnicodeError):
        raise AddressRefused("host_not_found") from None
    addresses = list(dict.fromkeys(ipaddress.ip_address(a) for a in answers))
    if not addresses:
        raise AddressRefused("host_not_found")
    if not all(address_allowed(a, allowed) for a in addresses):
        raise AddressRefused("address_not_allowed")
    return addresses[0]


# --- Connections ------------------------------------------------------------------------


def _ssl(tls: Tls) -> ssl.SSLContext | bool:
    if tls == "disable":
        return False
    # `require`: encrypted, the certificate not verified (libpq's sslmode=require). Verifying
    # it needs the host name passed to TLS while connecting to the pinned address; later.
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def _connect_args(target: Target, address: IPAddress, operation_seconds: float) -> dict[str, Any]:
    """The driver's arguments. `operation_seconds` bounds connecting and each statement."""
    return {
        "host": str(address),
        "port": target.port,
        "user": target.user,
        "password": target.password,  # always given, so no password file is read
        "database": target.database,
        "ssl": _ssl(target.tls),
        "timeout": operation_seconds,
        "command_timeout": operation_seconds,
        "server_settings": {"application_name": APPLICATION_NAME},
    }


def _connect_error(exc: BaseException) -> ConnectFailed:
    if isinstance(exc, asyncpg.PostgresError):
        state = exc.sqlstate or ""
        # 28xxx: authentication and authorisation; 3D000: no such database.
        reason: Literal["unreachable", "login_failed"] = (
            "login_failed" if state.startswith("28") or state == "3D000" else "unreachable"
        )
        return ConnectFailed(reason, f"sqlstate={state}")
    return ConnectFailed("unreachable", type(exc).__name__)


_NETWORK_ERRORS = (OSError, TimeoutError, asyncpg.InterfaceError)


@contextmanager
def _queries() -> Iterator[None]:
    try:
        yield
    except asyncpg.PostgresError as exc:
        raise QueryFailed(exc.sqlstate, type(exc).__name__) from None
    except _NETWORK_ERRORS as exc:
        raise QueryFailed(None, type(exc).__name__) from None


class Connection:
    """A connection to a tenant database. Statements fail with QueryFailed only."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    async def fetch(self, query: str, *args: object) -> list[dict[str, Any]]:
        with _queries():
            return [dict(row) for row in await self._raw.fetch(query, *args)]

    async def fetchrow(self, query: str, *args: object) -> dict[str, Any] | None:
        with _queries():
            row = await self._raw.fetchrow(query, *args)
        return dict(row) if row is not None else None

    async def execute(self, query: str, *args: object) -> None:
        with _queries():
            await self._raw.execute(query, *args)


async def _close_connection(raw: Any, seconds: float) -> None:
    try:
        async with asyncio.timeout(seconds):
            await raw.close()
    except _NETWORK_ERRORS:
        raw.terminate()  # a graceful close failed or took too long: drop the socket


@asynccontextmanager
async def connect(
    target: Target, *, allowed: Sequence[IPNetwork], operation_seconds: float
) -> AsyncIterator[Connection]:
    """One connection to the target's checked address, closed on exit. `operation_seconds`
    bounds connecting and each statement; wrap the whole in `asyncio.timeout` for a
    deadline."""
    address = await resolve(target.host, target.port, allowed)
    try:
        raw = await asyncpg.connect(**_connect_args(target, address, operation_seconds))
    except (asyncpg.PostgresError, *_NETWORK_ERRORS) as exc:
        raise _connect_error(exc) from None
    try:
        yield Connection(raw)
    finally:
        await _close_connection(raw, operation_seconds)


# --- Pools ------------------------------------------------------------------------------


class Pool:
    """A bounded pool for one data source, pinned to the address checked when it opened."""

    def __init__(self, raw: Any, address: IPAddress, timeout: float) -> None:
        self._raw = raw
        self.address = address
        self._timeout = timeout

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[Connection]:
        try:
            raw = await self._raw.acquire(timeout=self._timeout)
        except (asyncpg.PostgresError, *_NETWORK_ERRORS) as exc:
            raise _connect_error(exc) from None
        try:
            yield Connection(raw)
        finally:
            await self._raw.release(raw)

    def size(self) -> int:
        """Open connections."""
        size: int = self._raw.get_size()
        return size

    def is_closed(self) -> bool:
        closed: bool = self._raw.is_closing()
        return closed

    async def close(self) -> None:
        """Waits for connections in use to be returned, up to the timeout, then drops them."""
        try:
            await asyncio.wait_for(self._raw.close(), self._timeout)
        except TimeoutError:
            self._raw.terminate()


Key = tuple[UUID, UUID]  # tenant id, data source id


class Pools:
    """The process's pools to tenant databases, at most `max_pools`, least recently used
    closed first. A pool opens no connection until one is acquired."""

    def __init__(
        self,
        *,
        allowed: Sequence[IPNetwork],
        timeout: float,
        size: int,
        max_pools: int = 64,
        idle_seconds: float = 60.0,
    ) -> None:
        self.allowed = list(allowed)
        self.timeout = timeout
        self._size = size
        self._max = max_pools
        self._idle = idle_seconds
        self._pools: OrderedDict[Key, Pool] = OrderedDict()
        self._lock = asyncio.Lock()

    def __len__(self) -> int:
        return len(self._pools)

    async def get(self, key: Key, load: Callable[[], Awaitable[Target]]) -> Pool:
        """The pool for a data source, made from `load()` (which decrypts its target) when
        there is none."""
        async with self._lock:
            pool = self._hit(key)
        if pool is not None:
            return pool
        # Outside the lock: a slow lookup for one source does not hold up the others.
        target = await load()
        opened = await self._open(target)
        surplus: list[Pool] = []
        async with self._lock:
            pool = self._hit(key)
            if pool is None:
                pool = self._pools[key] = opened
                while len(self._pools) > self._max:
                    surplus.append(self._pools.popitem(last=False)[1])
            else:  # another caller opened it first
                surplus.append(opened)
        for extra in surplus:
            await extra.close()
        return pool

    def _hit(self, key: Key) -> Pool | None:
        pool = self._pools.get(key)
        if pool is not None:
            self._pools.move_to_end(key)
        return pool

    async def _open(self, target: Target) -> Pool:
        address = await resolve(target.host, target.port, self.allowed)
        raw = await asyncpg.create_pool(
            **_connect_args(target, address, self.timeout),
            min_size=0,
            max_size=self._size,
            max_inactive_connection_lifetime=self._idle,
        )
        return Pool(raw, address, self.timeout)

    async def discard(self, key: Key) -> None:
        """Closes a source's pool, if this process has one (a deleted or changed source)."""
        async with self._lock:
            pool = self._pools.pop(key, None)
        if pool is not None:
            await pool.close()

    async def close(self) -> None:
        async with self._lock:
            pools = list(self._pools.values())
            self._pools.clear()
        for pool in pools:
            await pool.close()
