"""Envelope encryption (core/crypto.py): the ciphertext's bindings, the providers, the cache."""

import base64
from typing import cast
from uuid import UUID

import boto3
import pytest
from botocore.stub import Stubber

from lotse.core import crypto
from lotse.core.crypto import (
    DecryptionFailed,
    Keyring,
    KeyUnavailable,
    KmsKeyProvider,
    LocalKeyProvider,
    StoredKey,
    WrappedKey,
)
from lotse.settings import Settings

TENANT_A = UUID("00000000-0000-7000-8000-00000000000a")
TENANT_B = UUID("00000000-0000-7000-8000-00000000000b")
MASTER = bytes(range(32))
KEY_ARN = "arn:aws:kms:eu-central-1:000000000000:key/00000000-0000-0000-0000-000000000000"
SECRET = b"postgresql://reader:pass@db.example.test/shop"


class FakeStore:
    """`tenant_keys` in memory. `race` stores a rival key just before an add, as a concurrent
    first use would."""

    def __init__(self) -> None:
        self.rows: dict[tuple[UUID, int], StoredKey] = {}
        self.race: StoredKey | None = None

    async def latest(self, tenant_id: UUID) -> StoredKey | None:
        versions = [v for (t, v) in self.rows if t == tenant_id]
        return self.rows[(tenant_id, max(versions))] if versions else None

    async def get(self, tenant_id: UUID, version: int) -> StoredKey | None:
        return self.rows.get((tenant_id, version))

    async def add(self, tenant_id: UUID, stored: StoredKey) -> bool:
        if self.race is not None:
            self.rows[(tenant_id, self.race.version)] = self.race
            self.race = None
        if (tenant_id, stored.version) in self.rows:
            return False
        self.rows[(tenant_id, stored.version)] = stored
        return True


class CountingProvider(LocalKeyProvider):
    def __init__(self, master: bytes) -> None:
        super().__init__(master)
        self.unwraps = 0

    async def unwrap(self, tenant_id: UUID, key: WrappedKey) -> bytes:
        self.unwraps += 1
        return await super().unwrap(tenant_id, key)


@pytest.fixture
def store() -> FakeStore:
    return FakeStore()


@pytest.fixture
def keyring() -> Keyring:
    return Keyring(LocalKeyProvider(MASTER))


async def test_a_secret_round_trips_and_the_first_use_makes_one_key(
    store: FakeStore, keyring: Keyring
) -> None:
    first = await keyring.encrypt(store, TENANT_A, "data_source_dsn", SECRET)
    second = await keyring.encrypt(store, TENANT_A, "data_source_dsn", SECRET)
    assert SECRET not in first
    assert first != second  # a new nonce each time
    assert await keyring.decrypt(store, TENANT_A, "data_source_dsn", first) == SECRET
    assert await keyring.decrypt(store, TENANT_A, "data_source_dsn", second) == SECRET
    assert list(store.rows) == [(TENANT_A, 1)]
    assert store.rows[(TENANT_A, 1)].key.provider == "local"


async def test_a_ciphertext_does_not_decrypt_for_another_tenant() -> None:
    """Even with the same data key: the tenant is part of the associated data. (A real
    wrapped key is bound to its tenant as well; the next tests check that layer.)"""

    class SameKeyForEveryone(FakeStore):
        async def get(self, tenant_id: UUID, version: int) -> StoredKey | None:
            return await super().get(TENANT_A, version)

    class UnboundProvider:
        name: crypto.ProviderName = "local"

        async def generate(self, tenant_id: UUID) -> tuple[bytes, WrappedKey]:
            return MASTER, WrappedKey("local", "local:test", MASTER)

        async def unwrap(self, tenant_id: UUID, key: WrappedKey) -> bytes:
            return key.wrapped

    store = SameKeyForEveryone()
    keyring = Keyring(UnboundProvider())
    blob = await keyring.encrypt(store, TENANT_A, "data_source_dsn", SECRET)
    assert await keyring.decrypt(store, TENANT_A, "data_source_dsn", blob) == SECRET
    with pytest.raises(DecryptionFailed, match="for this tenant"):
        await keyring.decrypt(store, TENANT_B, "data_source_dsn", blob)


async def test_another_tenants_wrapped_key_does_not_open(keyring: Keyring) -> None:
    class SameRowForEveryone(FakeStore):
        async def get(self, tenant_id: UUID, version: int) -> StoredKey | None:
            return await super().get(TENANT_A, version)

    store = SameRowForEveryone()
    blob = await keyring.encrypt(store, TENANT_A, "data_source_dsn", SECRET)
    with pytest.raises(KeyUnavailable, match="does not open"):
        await keyring.decrypt(store, TENANT_B, "data_source_dsn", blob)


async def test_another_tenant_without_a_key_cannot_decrypt(
    store: FakeStore, keyring: Keyring
) -> None:
    blob = await keyring.encrypt(store, TENANT_A, "data_source_dsn", SECRET)
    with pytest.raises(DecryptionFailed, match="no data key"):
        await keyring.decrypt(store, TENANT_B, "data_source_dsn", blob)


async def test_another_purpose_and_an_unknown_one_are_refused(
    store: FakeStore, keyring: Keyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = cast(crypto.Purpose, "api_token")  # not a Purpose: a caller the type check missed
    blob = await keyring.encrypt(store, TENANT_A, "data_source_dsn", SECRET)
    with pytest.raises(ValueError, match="unknown purpose"):
        await keyring.encrypt(store, TENANT_A, other, SECRET)
    monkeypatch.setattr(crypto, "PURPOSES", frozenset({"data_source_dsn", "api_token"}))
    with pytest.raises(DecryptionFailed):
        await keyring.decrypt(store, TENANT_A, other, blob)


@pytest.mark.parametrize("position", [0, 4, 5, 17, -1])
async def test_a_changed_byte_is_refused(store: FakeStore, keyring: Keyring, position: int) -> None:
    """Format, key version, nonce and body: every part is checked."""
    blob = bytearray(await keyring.encrypt(store, TENANT_A, "data_source_dsn", SECRET))
    blob[position] ^= 0x01
    with pytest.raises(DecryptionFailed):
        await keyring.decrypt(store, TENANT_A, "data_source_dsn", bytes(blob))


async def test_a_short_ciphertext_is_refused(store: FakeStore, keyring: Keyring) -> None:
    with pytest.raises(DecryptionFailed, match="too short"):
        await keyring.decrypt(store, TENANT_A, "data_source_dsn", b"\x01\x00\x00\x00\x01")


async def test_the_newest_version_encrypts_and_older_ones_still_decrypt(
    store: FakeStore, keyring: Keyring
) -> None:
    old = await keyring.encrypt(store, TENANT_A, "data_source_dsn", SECRET)
    _, wrapped = await keyring.provider.generate(TENANT_A)
    store.rows[(TENANT_A, 2)] = StoredKey(2, wrapped)
    new = await keyring.encrypt(store, TENANT_A, "data_source_dsn", SECRET)
    assert new[1:5] == (2).to_bytes(4, "big")
    assert await keyring.decrypt(store, TENANT_A, "data_source_dsn", old) == SECRET
    assert await keyring.decrypt(store, TENANT_A, "data_source_dsn", new) == SECRET


async def test_a_concurrent_first_use_takes_the_key_stored_first(
    store: FakeStore, keyring: Keyring
) -> None:
    _, rival = await keyring.provider.generate(TENANT_A)
    store.race = StoredKey(1, rival)
    blob = await keyring.encrypt(store, TENANT_A, "data_source_dsn", SECRET)
    assert store.rows[(TENANT_A, 1)].key == rival
    # A keyring that never saw the losing key decrypts with the stored one.
    fresh = Keyring(LocalKeyProvider(MASTER))
    assert await fresh.decrypt(store, TENANT_A, "data_source_dsn", blob) == SECRET


async def test_unwrapped_keys_are_cached_for_a_while(store: FakeStore) -> None:
    now = [0.0]
    provider = CountingProvider(MASTER)
    keyring = Keyring(provider, cache_seconds=300, clock=lambda: now[0])
    blob = await Keyring(LocalKeyProvider(MASTER)).encrypt(
        store, TENANT_A, "data_source_dsn", SECRET
    )
    await keyring.decrypt(store, TENANT_A, "data_source_dsn", blob)
    await keyring.decrypt(store, TENANT_A, "data_source_dsn", blob)
    assert provider.unwraps == 1
    now[0] = 301.0
    await keyring.decrypt(store, TENANT_A, "data_source_dsn", blob)
    assert provider.unwraps == 2


async def test_the_cache_holds_at_most_its_size(store: FakeStore) -> None:
    provider = CountingProvider(MASTER)
    keyring = Keyring(provider, cache_size=1)
    writer = Keyring(LocalKeyProvider(MASTER))
    a = await writer.encrypt(store, TENANT_A, "data_source_dsn", SECRET)
    b = await writer.encrypt(store, TENANT_B, "data_source_dsn", SECRET)
    for blob, tenant in [(a, TENANT_A), (b, TENANT_B), (a, TENANT_A)]:
        await keyring.decrypt(store, tenant, "data_source_dsn", blob)
    assert provider.unwraps == 3


async def test_a_key_wrapped_by_another_local_key_is_refused_by_name(store: FakeStore) -> None:
    blob = await Keyring(LocalKeyProvider(MASTER)).encrypt(
        store, TENANT_A, "data_source_dsn", SECRET
    )
    other = Keyring(LocalKeyProvider(bytes(32)))
    with pytest.raises(KeyUnavailable, match="another local key"):
        await other.decrypt(store, TENANT_A, "data_source_dsn", blob)


async def test_a_wrapped_key_only_opens_for_its_tenant() -> None:
    provider = LocalKeyProvider(MASTER)
    _, wrapped = await provider.generate(TENANT_A)
    with pytest.raises(KeyUnavailable, match="does not open"):
        await provider.unwrap(TENANT_B, wrapped)


async def test_a_local_key_is_refused_by_the_kms_provider_without_a_call(
    store: FakeStore,
) -> None:
    blob = await Keyring(LocalKeyProvider(MASTER)).encrypt(
        store, TENANT_A, "data_source_dsn", SECRET
    )
    client = boto3.client("kms", region_name="eu-central-1")
    with Stubber(client) as stub:  # no responses queued: any call would fail the test
        kms = Keyring(KmsKeyProvider(KEY_ARN, client))
        with pytest.raises(KeyUnavailable, match="local provider, this one is kms"):
            await kms.decrypt(store, TENANT_A, "data_source_dsn", blob)
        stub.assert_no_pending_responses()


async def test_kms_is_called_with_the_tenant_in_the_encryption_context(
    store: FakeStore,
) -> None:
    client = boto3.client("kms", region_name="eu-central-1")
    context = {"tenant_id": str(TENANT_A), "purpose": "data-key"}
    data_key, wrapped = bytes(range(100, 132)), b"\x01" * 184
    with Stubber(client) as stub:
        stub.add_response(
            "generate_data_key",
            {"Plaintext": data_key, "CiphertextBlob": wrapped, "KeyId": KEY_ARN},
            {"KeyId": "alias/lotse-demo-app", "KeySpec": "AES_256", "EncryptionContext": context},
        )
        stub.add_response(
            "decrypt",
            {"Plaintext": data_key, "KeyId": KEY_ARN},
            {"CiphertextBlob": wrapped, "KeyId": KEY_ARN, "EncryptionContext": context},
        )
        writer = Keyring(KmsKeyProvider("alias/lotse-demo-app", client))
        blob = await writer.encrypt(store, TENANT_A, "data_source_dsn", SECRET)
        assert store.rows[(TENANT_A, 1)].key == WrappedKey("kms", KEY_ARN, wrapped)
        reader = Keyring(KmsKeyProvider("alias/lotse-demo-app", client))
        assert await reader.decrypt(store, TENANT_A, "data_source_dsn", blob) == SECRET
        stub.assert_no_pending_responses()


async def test_a_kms_refusal_names_its_code_only(store: FakeStore) -> None:
    client = boto3.client("kms", region_name="eu-central-1")
    with Stubber(client) as stub:
        stub.add_client_error(
            "generate_data_key", service_error_code="AccessDeniedException", service_message="no"
        )
        keyring = Keyring(KmsKeyProvider(KEY_ARN, client))
        with pytest.raises(KeyUnavailable) as raised:
            await keyring.encrypt(store, TENANT_A, "data_source_dsn", SECRET)
    assert str(raised.value) == "KMS GenerateDataKey failed: AccessDeniedException"
    assert store.rows == {}


def settings(**values: object) -> Settings:
    return Settings(
        _env_file=None,
        s3_bucket="lotse-test",
        database_url="postgresql+asyncpg://app:pw@db.test/lotse",
        platform_database_url="postgresql://platform:pw@db.test/lotse",
        redis_url="redis://redis.test/0",
        oidc_issuer="http://issuer.test/realms/lotse",
        oidc_jwks_url="http://issuer.test/jwks",
        **values,
    )


def test_the_keyring_refuses_to_build_without_its_key() -> None:
    with pytest.raises(ValueError, match="LOTSE_CRYPTO_LOCAL_KEY must be set"):
        crypto.build_keyring(settings())
    with pytest.raises(ValueError, match="LOTSE_CRYPTO_KMS_KEY_ID must be set"):
        crypto.build_keyring(settings(crypto_provider="kms"))


@pytest.mark.parametrize(
    ("value", "message"),
    [("not base64!", "not base64"), (base64.b64encode(bytes(16)).decode(), "32 bytes")],
)
def test_a_bad_local_key_is_refused(value: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        crypto.build_keyring(settings(crypto_local_key=value))


def test_the_settings_choose_the_provider() -> None:
    local = crypto.build_keyring(settings(crypto_local_key=crypto.new_local_key()))
    assert isinstance(local.provider, LocalKeyProvider)
    kms = crypto.build_keyring(settings(crypto_provider="kms", crypto_kms_key_id=KEY_ARN))
    assert isinstance(kms.provider, KmsKeyProvider)


def test_a_new_local_key_is_32_random_bytes(capsys: pytest.CaptureFixture[str]) -> None:
    crypto.main(["new-local-key"])
    printed = capsys.readouterr().out.strip()
    assert len(base64.b64decode(printed, validate=True)) == 32
    assert printed != crypto.new_local_key()
