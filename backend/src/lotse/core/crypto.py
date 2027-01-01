"""Envelope encryption of tenant secrets (M5 slice 1, spec sections 11 and 14, ADR 0020).

A secret is encrypted with AES-256-GCM under its tenant's data key. The data key is stored
only wrapped, in `tenant_keys`, by a key provider: AWS KMS in AWS, a local key elsewhere.
A tenant's first encryption makes its key.

A ciphertext is `format | key version | nonce | AES-GCM output`. The associated data binds it
to its format, tenant, purpose and key version: moved to another tenant or another field, or
given another version, it fails to decrypt instead of decrypting to something.

Unwrapped data keys stay in this process's memory for a few minutes, so a decryption is not
a KMS call each time. Nothing here logs or raises with key material or plaintext.

`python -m lotse.core.crypto new-local-key` prints a new local key for LOTSE_CRYPTO_LOCAL_KEY.
"""

import argparse
import asyncio
import base64
import binascii
import hashlib
import os
import struct
import sys
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol
from uuid import UUID

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from lotse.core.ids import new_id
from lotse.settings import Settings

if TYPE_CHECKING:
    from mypy_boto3_kms import KMSClient

# What a secret is for. A ciphertext made for one purpose does not decrypt as another.
Purpose = Literal["data_source_dsn"]
PURPOSES: frozenset[str] = frozenset({"data_source_dsn"})

FORMAT = 1
_HEADER = struct.Struct(">BI")  # format, key version
NONCE_BYTES = 12
KEY_BYTES = 32
_TAG_BYTES = 16

ProviderName = Literal["local", "kms"]


class CryptoError(Exception):
    """Base of this module's errors. Messages never carry key material or plaintext."""


class DecryptionFailed(CryptoError):
    """The ciphertext is damaged, or belongs to another tenant, purpose or key."""


class KeyUnavailable(CryptoError):
    """The data key cannot be made or unwrapped: wrong provider or key, or the provider failed."""


@dataclass(frozen=True)
class WrappedKey:
    provider: ProviderName
    key_ref: str  # the wrapping key: a KMS key ARN, or a fingerprint of the local key
    wrapped: bytes


@dataclass(frozen=True)
class StoredKey:
    version: int
    key: WrappedKey


class KeyProvider(Protocol):
    """Makes and unwraps data keys. Bound to the tenant, so a key cannot change tenants."""

    name: ProviderName

    async def generate(self, tenant_id: UUID) -> tuple[bytes, WrappedKey]: ...

    async def unwrap(self, tenant_id: UUID, key: WrappedKey) -> bytes: ...


class KeyStore(Protocol):
    """Where wrapped data keys live: `tenant_keys`, or a fake in the unit tests."""

    async def latest(self, tenant_id: UUID) -> StoredKey | None: ...

    async def get(self, tenant_id: UUID, version: int) -> StoredKey | None: ...

    async def add(self, tenant_id: UUID, stored: StoredKey) -> bool:
        """Store the key unless that version exists. False: another caller stored one first."""
        ...


class LocalKeyProvider:
    """Wraps data keys with AES-GCM under a key from the settings. Development, CI and tests."""

    name: ProviderName = "local"

    def __init__(self, master_key: bytes) -> None:
        if len(master_key) != KEY_BYTES:
            raise ValueError(f"the local key must be {KEY_BYTES} bytes")
        self._aead = AESGCM(master_key)
        # Identifies the key without revealing it, so a changed key is reported as such.
        digest = hashlib.sha256(b"lotse local key reference\x00" + master_key).hexdigest()
        self.key_ref = f"local:{digest[:16]}"

    async def generate(self, tenant_id: UUID) -> tuple[bytes, WrappedKey]:
        data_key = os.urandom(KEY_BYTES)
        nonce = os.urandom(NONCE_BYTES)
        wrapped = nonce + self._aead.encrypt(nonce, data_key, _wrap_aad(tenant_id))
        return data_key, WrappedKey(self.name, self.key_ref, wrapped)

    async def unwrap(self, tenant_id: UUID, key: WrappedKey) -> bytes:
        _check_provider(self.name, key)
        if key.key_ref != self.key_ref:
            raise KeyUnavailable("the data key was wrapped by another local key")
        nonce, body = key.wrapped[:NONCE_BYTES], key.wrapped[NONCE_BYTES:]
        try:
            return self._aead.decrypt(nonce, body, _wrap_aad(tenant_id))
        except InvalidTag:
            raise KeyUnavailable("the wrapped data key does not open with the local key") from None


class KmsKeyProvider:
    """Wraps data keys with a KMS key. The encryption context names the tenant, and the
    instance role may use the key only with that context (Terraform, modules/node)."""

    name: ProviderName = "kms"

    def __init__(self, key_id: str, client: "KMSClient") -> None:
        self.key_id = key_id
        self._client = client

    async def generate(self, tenant_id: UUID) -> tuple[bytes, WrappedKey]:
        try:
            response = await asyncio.to_thread(
                self._client.generate_data_key,
                KeyId=self.key_id,
                KeySpec="AES_256",
                EncryptionContext=_kms_context(tenant_id),
            )
        except (ClientError, BotoCoreError) as exc:
            raise KeyUnavailable(f"KMS GenerateDataKey failed: {_aws_code(exc)}") from None
        # The response names the key by its ARN, whatever key_id was: stored, it pins the key.
        return response["Plaintext"], WrappedKey(
            self.name, response["KeyId"], response["CiphertextBlob"]
        )

    async def unwrap(self, tenant_id: UUID, key: WrappedKey) -> bytes:
        _check_provider(self.name, key)
        try:
            response = await asyncio.to_thread(
                self._client.decrypt,
                CiphertextBlob=key.wrapped,
                KeyId=key.key_ref,
                EncryptionContext=_kms_context(tenant_id),
            )
        except (ClientError, BotoCoreError) as exc:
            raise KeyUnavailable(f"KMS Decrypt failed: {_aws_code(exc)}") from None
        return response["Plaintext"]


class SqlKeyStore:
    """`tenant_keys` through a tenant session: row-level security limits it to that tenant,
    and the application role can add keys but never change one."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def latest(self, tenant_id: UUID) -> StoredKey | None:
        return await self._one(
            "SELECT version, provider, key_ref, wrapped FROM tenant_keys "
            "WHERE tenant_id = :tenant ORDER BY version DESC LIMIT 1",
            {"tenant": tenant_id},
        )

    async def get(self, tenant_id: UUID, version: int) -> StoredKey | None:
        return await self._one(
            "SELECT version, provider, key_ref, wrapped FROM tenant_keys "
            "WHERE tenant_id = :tenant AND version = :version",
            {"tenant": tenant_id, "version": version},
        )

    async def add(self, tenant_id: UUID, stored: StoredKey) -> bool:
        # A concurrent first use waits on the unique index and then inserts nothing.
        inserted = await self._session.execute(
            text(
                "INSERT INTO tenant_keys (id, tenant_id, version, provider, key_ref, wrapped) "
                "VALUES (:id, :tenant, :version, :provider, :key_ref, :wrapped) "
                "ON CONFLICT (tenant_id, version) DO NOTHING RETURNING id"
            ),
            {
                "id": new_id(),
                "tenant": tenant_id,
                "version": stored.version,
                "provider": stored.key.provider,
                "key_ref": stored.key.key_ref,
                "wrapped": stored.key.wrapped,
            },
        )
        return inserted.first() is not None

    async def _one(self, query: str, params: dict[str, object]) -> StoredKey | None:
        row = (await self._session.execute(text(query), params)).first()
        if row is None:
            return None
        return StoredKey(row.version, WrappedKey(row.provider, row.key_ref, bytes(row.wrapped)))


class Keyring:
    """Encrypts and decrypts a tenant's secrets under its data key."""

    def __init__(
        self,
        provider: KeyProvider,
        *,
        cache_seconds: float = 300.0,
        cache_size: int = 1024,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.provider = provider
        self._cache_seconds = cache_seconds
        self._cache_size = cache_size
        self._clock = clock
        # Keyed by the wrapped bytes too: a key from a transaction that rolled back never
        # stands in for the key another transaction stored under the same version.
        self._cache: OrderedDict[tuple[UUID, int, bytes], tuple[float, bytes]] = OrderedDict()

    async def encrypt(
        self, store: KeyStore, tenant_id: UUID, purpose: Purpose, plaintext: bytes
    ) -> bytes:
        _check_purpose(purpose)
        stored, data_key = await self._current(store, tenant_id)
        header = _HEADER.pack(FORMAT, stored.version)
        nonce = os.urandom(NONCE_BYTES)
        body = AESGCM(data_key).encrypt(nonce, plaintext, _aad(header, tenant_id, purpose))
        return header + nonce + body

    async def decrypt(
        self, store: KeyStore, tenant_id: UUID, purpose: Purpose, ciphertext: bytes
    ) -> bytes:
        _check_purpose(purpose)
        if len(ciphertext) < _HEADER.size + NONCE_BYTES + _TAG_BYTES:
            raise DecryptionFailed("the ciphertext is too short")
        header = ciphertext[: _HEADER.size]
        form, version = _HEADER.unpack(header)
        if form != FORMAT:
            raise DecryptionFailed(f"unknown ciphertext format {form}")
        stored = await store.get(tenant_id, version)
        if stored is None:
            raise DecryptionFailed("no data key of that version for this tenant")
        data_key = await self._unwrap(tenant_id, stored)
        nonce = ciphertext[_HEADER.size : _HEADER.size + NONCE_BYTES]
        body = ciphertext[_HEADER.size + NONCE_BYTES :]
        try:
            return AESGCM(data_key).decrypt(nonce, body, _aad(header, tenant_id, purpose))
        except InvalidTag:
            raise DecryptionFailed("the ciphertext does not decrypt for this tenant") from None

    async def _current(self, store: KeyStore, tenant_id: UUID) -> tuple[StoredKey, bytes]:
        stored = await store.latest(tenant_id)
        if stored is not None:
            return stored, await self._unwrap(tenant_id, stored)
        data_key, wrapped = await self.provider.generate(tenant_id)
        made = StoredKey(1, wrapped)
        if await store.add(tenant_id, made):
            self._remember(tenant_id, made, data_key)
            return made, data_key
        winner = await store.latest(tenant_id)
        if winner is None:  # stored by someone, then gone: cannot happen without a delete
            raise KeyUnavailable("the tenant's data key disappeared while it was being made")
        return winner, await self._unwrap(tenant_id, winner)

    async def _unwrap(self, tenant_id: UUID, stored: StoredKey) -> bytes:
        slot = (tenant_id, stored.version, stored.key.wrapped)
        now = self._clock()
        cached = self._cache.get(slot)
        if cached is not None and cached[0] > now:
            self._cache.move_to_end(slot)
            return cached[1]
        data_key = await self.provider.unwrap(tenant_id, stored.key)
        if len(data_key) != KEY_BYTES:
            raise KeyUnavailable("the unwrapped data key has the wrong length")
        self._remember(tenant_id, stored, data_key)
        return data_key

    def _remember(self, tenant_id: UUID, stored: StoredKey, data_key: bytes) -> None:
        slot = (tenant_id, stored.version, stored.key.wrapped)
        self._cache[slot] = (self._clock() + self._cache_seconds, data_key)
        self._cache.move_to_end(slot)
        while len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)


def key_configured(settings: Settings) -> bool:
    """Whether the settings name the key their provider needs. The API builds no keyring
    without it, and the routes that need one answer 503."""
    if settings.crypto_provider == "kms":
        return bool(settings.crypto_kms_key_id)
    return settings.crypto_local_key is not None


def build_keyring(settings: Settings) -> Keyring:
    """The keyring the settings describe. Refuses to build without the provider's key."""
    if settings.crypto_provider == "kms":
        if not settings.crypto_kms_key_id:
            raise ValueError("LOTSE_CRYPTO_KMS_KEY_ID must be set for the kms provider")
        client: KMSClient = boto3.client("kms", region_name=settings.crypto_kms_region)
        return Keyring(KmsKeyProvider(settings.crypto_kms_key_id, client))
    if settings.crypto_local_key is None:
        raise ValueError(
            "LOTSE_CRYPTO_LOCAL_KEY must be set for the local provider "
            "(python -m lotse.core.crypto new-local-key)"
        )
    return Keyring(LocalKeyProvider(parse_local_key(settings.crypto_local_key.get_secret_value())))


def parse_local_key(value: str) -> bytes:
    try:
        key = base64.b64decode(value, validate=True)
    except binascii.Error:
        raise ValueError("LOTSE_CRYPTO_LOCAL_KEY is not base64") from None
    if len(key) != KEY_BYTES:
        raise ValueError(f"LOTSE_CRYPTO_LOCAL_KEY must hold {KEY_BYTES} bytes")
    return key


def new_local_key() -> str:
    return base64.b64encode(os.urandom(KEY_BYTES)).decode()


def _aad(header: bytes, tenant_id: UUID, purpose: str) -> bytes:
    return b"lotse secret\x00" + header + tenant_id.bytes + purpose.encode()


def _wrap_aad(tenant_id: UUID) -> bytes:
    return b"lotse data key\x00" + tenant_id.bytes


def _kms_context(tenant_id: UUID) -> dict[str, str]:
    return {"tenant_id": str(tenant_id), "purpose": "data-key"}


def _check_purpose(purpose: str) -> None:
    if purpose not in PURPOSES:
        raise ValueError(f"unknown purpose {purpose!r}")


def _check_provider(name: ProviderName, key: WrappedKey) -> None:
    if key.provider != name:
        raise KeyUnavailable(
            f"the data key was wrapped by the {key.provider} provider, this one is {name}"
        )


def _aws_code(exc: ClientError | BotoCoreError) -> str:
    if isinstance(exc, ClientError):
        return str(exc.response.get("Error", {}).get("Code", "unknown"))
    return type(exc).__name__


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m lotse.core.crypto", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("new-local-key", help="print a new key for LOTSE_CRYPTO_LOCAL_KEY")
    parser.parse_args(argv)
    sys.stdout.write(new_local_key() + "\n")


if __name__ == "__main__":
    main()
