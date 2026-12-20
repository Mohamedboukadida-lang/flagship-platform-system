# 0008: How pods on the demo node reach S3

Status: accepted by the owner, 2026-12-20 (M1 slice 10). Written but not yet applied to an AWS account.

## Decision

The API and worker pods use the node's instance role, which they get from the instance metadata endpoint. Every other pod is kept away from that endpoint by network policy.

- The instance's metadata hop limit goes from 1 to 2 (IMDSv2 stays required). A pod is one network hop from the node, so with 1 no pod could reach the role.
- The instance role may get, put and delete objects under `tenants/` in the files bucket, and list the bucket (without it a missing object answers 403, not 404). Nothing else in S3.
- The chart adds a NetworkPolicy to its namespace: every pod except those labelled `api` or `worker` may reach anything but `169.254.169.254`. Pods without labels are covered too.
- The node's first boot adds the same policy to `kube-system` and `cert-manager`. k3s enforces network policies with its built-in controller.
- The application needs no change: boto3's default credential chain finds the role.

The files bucket is private, versioned (deleted or replaced files stay restorable for 30 days), encrypted with SSE-S3, refuses requests without TLS, has ACLs disabled and carries `prevent_destroy`.

## Why

It is the spec's design (section 16: the instance role "lets pods reach S3"), it needs no new moving parts, and credentials stay short-lived and rotated by AWS. Of the pods on the node, only the API and worker need AWS at all.

## Alternatives

- Self-hosted IRSA: k3s as an OIDC issuer, its discovery documents in a public S3 bucket, an IAM role per service account. Each pod gets only its own permissions, but it adds a public bucket, a first-boot upload of the signing keys, and a trust setup that cannot be tested without a running cluster. Worth it with more workloads or on EKS, where it comes built in.
- An IAM user with access keys in the application secret: long-lived keys to rotate and to leak, against the project's no-stored-keys rule.
- IAM Roles Anywhere: needs a certificate authority to run.

## Consequences

- The API and worker pods can do everything the instance role can: pull from this project's ECR repositories and read the application secret, besides the files bucket. They already hold two of that secret's six values (their own database passwords); reading it adds the Postgres superuser, Keycloak database, Keycloak admin and demo user passwords. Splitting the role needs IRSA.
- A pod in a namespace not listed above can reach the role. Give every new namespace the same policy, or switch to IRSA.
- `hostNetwork` pods are not subject to network policy. None of ours use it.
- SSE-S3 instead of the spec's KMS key: no monthly key cost and no key policy to get right yet. The KMS key arrives with data-source secrets (M5); the bucket can switch then, which re-encrypts only new objects.
- `prevent_destroy` makes a plain `terraform destroy` of `envs/demo` fail; the runbook destroys everything else by target.
- Browser uploads with presigned URLs (the console, M3) will need a CORS rule on the bucket.
- ADR 0004's note that pods cannot reach the role is superseded.
