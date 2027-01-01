# Runbook: first deployment of the demo

Status: written from the Terraform and chart in this repository, **never executed**. Expect to fix things on the first run and record them in `docs/what-broke.md`.

Rules: never use root credentials. Read every `terraform plan` before `apply`. Nothing here is run by CI except the last step.

## What it costs

One `m7i.xlarge` (16 GiB, needed for the models, ADR 0015) with a 50 GB disk and an Elastic IP. On demand it costs about 0.24 USD an hour (third-party price trackers, 2026-12-26; check the AWS price list before the first apply), so about 176 USD a month running all the time. **Keep it stopped outside demo hours** ("Stop and start" below): the disk and the address cost about 8 USD a month on their own (estimate), and the KMS key for tenant secrets (ADR 0020) about 1 USD a month, plus 1 USD a month for each of its first two yearly rotations, and requests at a few cents per 10,000 (from memory of the AWS price list, 2026-12-30; check it). That leaves roughly 85 running hours under the default budget. The key stays when the demo is destroyed (`prevent_destroy`), so it is billed until it is deleted by hand. A budget alarm emails at 80 percent of `monthly_budget_usd` (default 30).

## 1. State bucket (once per AWS account)

```bash
terraform -chdir=deploy/terraform/bootstrap init
```

```bash
terraform -chdir=deploy/terraform/bootstrap apply
```

Note the `state_bucket` output. This directory keeps local state: do not delete `terraform.tfstate` there, and never destroy this root.

## 2. Infrastructure

```bash
cp deploy/terraform/envs/demo/terraform.tfvars.example deploy/terraform/envs/demo/terraform.tfvars
```

Edit `terraform.tfvars`: your alert email, and `existing_github_oidc_provider_arn` if the account already has the GitHub OIDC provider (an account can hold only one; another project may have created it).

```bash
terraform -chdir=deploy/terraform/envs/demo init -backend-config="bucket=<state_bucket>"
```

```bash
terraform -chdir=deploy/terraform/envs/demo plan -out demo.tfplan
```

```bash
terraform -chdir=deploy/terraform/envs/demo apply demo.tfplan
```

Commit the `.terraform.lock.hcl` files that `init` creates. The node installs k3s on first boot, which takes a few minutes; the log is `/var/log/lotse-bootstrap.log` on the node (reach it with Session Manager).

## 3. Application secret

Terraform creates the secret empty so that no password enters the state. Fill it once with six generated values. They go into URLs, so use hex:

```bash
python3 - <<'PY' > /tmp/lotse-secret.json
import json, secrets
keys = ["POSTGRES_PASSWORD", "LOTSE_APP_DB_PASSWORD", "LOTSE_PLATFORM_DB_PASSWORD",
        "KEYCLOAK_DB_PASSWORD", "KEYCLOAK_ADMIN_PASSWORD", "LOTSE_DEMO_PASSWORD"]
print(json.dumps({k: secrets.token_hex(16) for k in keys}))
PY
```

```bash
aws secretsmanager put-secret-value --secret-id lotse-demo/app --secret-string file:///tmp/lotse-secret.json
```

```bash
rm /tmp/lotse-secret.json
```

The database passwords take effect when Postgres first starts. Changing them later means changing them in Postgres too.

A model endpoint that needs a key (`apiKey: true` in the chart's `llm.providers` or `embeddings`) reads it from the same secret: `LOTSE_LLM_<NAME>_API_KEY` per chat provider, `LOTSE_EMBED_API_KEY` for embeddings. `put-secret-value` replaces the whole object, so merge the new key into the current value. The key is typed at a prompt, so it stays out of the shell history:

```bash
aws secretsmanager get-secret-value --secret-id lotse-demo/app --query SecretString --output text \
  | python3 -c 'import getpass, json, sys; d = json.load(sys.stdin); d["LOTSE_LLM_HOSTED_API_KEY"] = getpass.getpass("key: ", stream=sys.stderr); print(json.dumps(d))' > /tmp/lotse-secret.json
```

Then put it and remove the file, as above. The release copies the secret into the cluster on the next deploy; a running pod sees a changed key only after it restarts.

## 4. GitHub settings

Repository variables (Settings, Secrets and variables, Actions, Variables), from `terraform output`:

| Variable | Terraform output |
| --- | --- |
| `AWS_DEPLOY_ROLE_ARN` | `deploy_role_arn` |
| `NODE_INSTANCE_ID` | `node_instance_id` |
| `RELEASE_DOCUMENT` | `release_document` |
| `DEMO_HOST` | `demo_host` |

Create an environment named `demo` (Settings, Environments). Limit its deployment branches to `main` and add yourself as a required reviewer. The AWS role trusts this environment only. Optionally add an environment secret `DEMO_PASSWORD` with the value of `LOTSE_DEMO_PASSWORD`: the smoke test then also logs in.

## 5. Deploy

Every push to `main` that passes `ci` starts `deploy`, which waits for your approval. To check from your machine afterwards:

```bash
deploy/smoke.sh "https://<demo_host>"
```

The M0 exit gate is met when this prints that a user logged in and got their tenant (run it with `SMOKE_PASSWORD` set).

After the first deploy, check that only the API and worker reach the instance role (ADR 0008), from a Session Manager shell on the node (`sudo -i`, then `export KUBECONFIG=/etc/rancher/k3s/k3s.yaml`):

```bash
kubectl -n lotse exec deploy/lotse-worker -- python -c "import boto3, os; boto3.client('s3').head_bucket(Bucket=os.environ['LOTSE_S3_BUCKET']); print('worker reaches the bucket')"
```

```bash
kubectl -n lotse run imds-check --rm -i --restart=Never --image=curlimages/curl -- curl -sS -m 3 -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 60"
```

The first prints its line. The second must time out; if it returns a token, network policies are not enforced and every pod can use the instance role. Run it with `-n kube-system` as well.

## Stop and start

```bash
aws ec2 stop-instances --instance-ids <node_instance_id>
```

```bash
aws ec2 start-instances --instance-ids <node_instance_id>
```

The address, the disk and the cluster state survive. Pods restart from images cached on the node.

## Tear down

The files bucket and the KMS key (both in `module.storage`) carry `prevent_destroy`, so a plain `destroy` refuses to run. Destroy everything else:

```bash
terraform -chdir=deploy/terraform/envs/demo destroy -target=module.node -target=module.github_oidc -target=module.registry -target=module.secrets -target=module.network -target=aws_route53_record.demo -target=aws_budgets_budget.monthly
```

This deletes the node and its database; tenant files stay in the bucket and the key stays in KMS, and the next `apply` uses both again. The data keys it wrapped were in the database, so secrets stored before the destroy are gone with it. ECR repositories that still hold images block the destroy; empty them first. Never destroy `bootstrap`.

## Known limits

- The registry pull secret lasts 12 hours. A pod that restarts later starts from the image cached on the node; if the cache was pruned, run a deploy to refresh the secret.
- The k3s channel and the cert-manager chart are not pinned to exact versions yet.
- No HTTP to HTTPS redirect yet.
- No database backups yet (M1). The demo holds seed data only.
- Models (ADR 0015): Ollama runs in the cluster and pulls `nomic-embed-text`, `qwen2.5:3b` and `qwen2.5:7b` (about 7 GB) onto its volume on the first install. Helm waits 10 minutes (`--atomic`). If the image and the models take longer, the install rolls back, but the model volume stays: run the deploy again and the pull continues where it stopped. After that, a restart or a stopped node needs no download. Each model loads from disk on its first request after a restart, so the first chat turn is slow and its query rewrite falls back to the raw question.
- Memory on the 16 GiB node, as planned. Limits are from the chart. Expected use is measured for Ollama and the reranker (ADR 0010) and estimated for the rest. Measure with `kubectl top pod -A` on the first apply.

  | Pod | Request | Limit | Expected use |
  | --- | --- | --- | --- |
  | Ollama, three models loaded | 9Gi | 10Gi | 8.3 GiB, 8.6 GiB during a 3,600-token prompt (measured 2026-12-26) |
  | API, with the reranker | 768Mi | 1280Mi | 0.7 to 1 GiB (reranker 660 MiB resident, 940 MiB peak) |
  | Worker, 2 jobs at once | 256Mi | 1Gi | depends on the document; measure on a 50-page PDF |
  | Keycloak | 768Mi | 1Gi | 0.6 to 0.8 GiB |
  | Postgres | 256Mi | 1Gi | 0.2 to 0.4 GiB |
  | Redis | 32Mi | 128Mi | under 50 MiB |
  | k3s, Traefik, CoreDNS, cert-manager | | | about 0.5 GiB |

  Requests add up to about 11 GiB, expected use to about 12 GiB. During a rollout a second API pod runs until the first stops, about 0.7 GiB more for a minute.
