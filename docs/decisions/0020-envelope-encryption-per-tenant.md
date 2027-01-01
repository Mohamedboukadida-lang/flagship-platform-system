# 0020: Tenant secrets are envelope-encrypted under a data key per tenant

Status: accepted, 2026-12-30 (M5 slice 1). Decided in the build session from spec sections 11 and 14 ("the DSN is encrypted with a per-tenant data key from KMS"). Say if it should change.

## Decision

- `core/crypto.py` encrypts a tenant's secret (first: a data source's connection string) with AES-256-GCM under that tenant's data key. A ciphertext is a format byte, the key's version, a random 12-byte nonce and the AES-GCM output. The associated data holds the format, the tenant id, the purpose and the key version, so a ciphertext copied to another tenant, another field or another key version fails to decrypt.
- A tenant's data key is made on its first encryption and stored only wrapped, in `tenant_keys` (migration 0012): a tenant table under row-level security that the application role may read and insert but never update or delete. Each row records its provider and wrapping key, so a ciphertext is never offered to the wrong one.
- Two key providers behind one interface:
  - `kms` in AWS: `GenerateDataKey` and `Decrypt` on one KMS key, with the encryption context `{tenant_id, purpose: data-key}`. The node's role may call them on that key only, and only with exactly those context keys and that purpose (Terraform, `modules/node`).
  - `local` for development, CI and tests: the data key is wrapped with AES-GCM under `LOTSE_CRYPTO_LOCAL_KEY`, bound to the tenant id.
  Neither key has a default; the keyring refuses to start without the one its provider needs.
- Unwrapped data keys stay in the process's memory for 5 minutes (at most 1,024), keyed by tenant, version and wrapped bytes.
- Only `core/crypto.py` imports `cryptography`, and besides `core/storage.py` it is the only module that imports boto3 (import-linter).
- The KMS key rotates yearly (AWS keeps the old material for decryption), waits 30 days before a deletion, and carries `prevent_destroy`. Rotating a tenant's data key (a new version) is possible in the format but not built.

## Why

- A database dump, a backup or a leaked `tenant_keys` row reveals no secret: the data keys are useless without KMS, and KMS answers only the node's role, for a named tenant.
- One data key per tenant limits what one unwrapped key exposes, and deleting a tenant deletes its keys, which makes its secrets unreadable everywhere, backups included.
- Encrypting locally under a data key keeps KMS off the hot path: one call per tenant per five minutes per process, not per secret.
- The same code path runs locally and in CI with the local provider, so everything but the KMS call itself is tested on every push.

## Costs of this choice

- The KMS key costs about 1 USD a month, plus 1 USD for each of its first two rotations, and it stays when the demo is destroyed (runbook).
- The KMS path is checked with botocore's stubber and a Terraform test of the policy, never against real KMS until the first deployment.
- The local key is a secret too. Changed or lost, every secret stored under it is unreadable; it is not for anything but development and tests.
- An unwrapped key lives in process memory for up to 5 minutes. A process that is fully compromised can read it, as it could the secrets themselves.
- `tenant_keys` is a tenant table, not a platform table (ADR 0002): the application role can read its own tenant's wrapped keys. That is safe because a wrapped key opens only through the provider.

## Alternatives

- **A KMS call per secret** (`Encrypt` and `Decrypt` directly): simpler, but a KMS request on every use of a data source, a limit of 4 KiB per secret, and no way to work without AWS.
- **One application-wide key:** one key to lose; deleting a tenant would not make its secrets unreadable in backups.
- **A platform table for wrapped keys** behind `SECURITY DEFINER` functions: protects nothing more (a wrapped key needs the provider anyway) and needs a second connection on every encryption.
- **pgcrypto in the database:** the key would travel to the database with every query and could reach its logs.
- **AWS Encryption SDK:** a new dependency doing the same envelope with more formats than needed.

Update 2027-01-01 (M5 slice 3): the API builds the keyring only when its provider's key is set. Without a key it starts and the data-source routes answer 503 `not_configured`, so a deployment without data sources needs no key; a key that is set but malformed still stops startup.
