#!/usr/bin/env bash
# The end-to-end tests against the local stack, served as the cluster serves it: the console
# image behind a stand-in ingress on http://localhost:5173 (/api to the API, /auth to
# Keycloak), the API and worker on a database of their own, and a model stub.
#
# Needs: Linux (the ingress uses the host network), `make up`, `make console-setup`, the
# console image (E2E_CONSOLE_IMAGE, default lotse-console:ci, see AGENTS.md) and the ports
# 5173, 8000, 11500 and 18080 free (stop `make run` and the Vite dev server first).
#
#   console/e2e/run.sh                   every test; Playwright's arguments pass through
#   E2E_MODELS=ollama console/e2e/run.sh with the Ollama at localhost:11434 instead of the stub
#
# It drops and recreates the database lotse_e2e (never lotse). Logs: console/e2e/logs/.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT"
IMAGE="${E2E_CONSOLE_IMAGE:-lotse-console:ci}"
MODELS="${E2E_MODELS:-stub}"
DB=lotse_e2e
LOGS=console/e2e/logs
# The same nginx as the console image, so one pinned digest.
NGINX=$(sed -n 's/^FROM \(nginxinc\/[^ ]*\)$/\1/p' deploy/docker/console.Dockerfile)

fail() { echo "e2e: $*" >&2; exit 1; }
value() { grep -E "^$1=" .env | head -1 | cut -d= -f2-; }
wait_for() { # url, what
  for _ in $(seq 1 60); do curl -sf -o /dev/null "$1" && return 0; sleep 1; done
  fail "$2 did not answer at $1 within a minute (logs in $LOGS)"
}
wait_for_port() { # port, what
  for _ in $(seq 1 60); do (exec 3<> "/dev/tcp/127.0.0.1/$1") 2> /dev/null && return 0; sleep 1; done
  fail "$2 is not listening on port $1 after a minute (logs in $LOGS)"
}

[ -f .env ] || fail ".env is missing: run make setup"
[ -n "$NGINX" ] || fail "no nginx image found in deploy/docker/console.Dockerfile"
docker image inspect "$IMAGE" > /dev/null 2>&1 || fail "image $IMAGE not found: build it first"
case "$MODELS" in stub | ollama) ;; *) fail "E2E_MODELS is stub or ollama, not $MODELS" ;; esac
ports="5173 8000 18080"
[ "$MODELS" = stub ] && ports="$ports 11500"
for port in $ports; do
  if (exec 3<> "/dev/tcp/127.0.0.1/$port") 2> /dev/null; then fail "port $port is in use"; fi
done

# A database of its own, with the app's roles, the migrations and the demo tenants.
e2e_url() { # the .env URL with the database name replaced
  local url
  url=$(value "$1")
  [[ "$url" == */lotse ]] || fail "$1 in .env does not end in /lotse"
  echo "${url%/lotse}/$DB"
}
export LOTSE_DATABASE_URL LOTSE_PLATFORM_DATABASE_URL LOTSE_MIGRATIONS_DATABASE_URL
LOTSE_DATABASE_URL=$(e2e_url LOTSE_DATABASE_URL)
LOTSE_PLATFORM_DATABASE_URL=$(e2e_url LOTSE_PLATFORM_DATABASE_URL)
LOTSE_MIGRATIONS_DATABASE_URL=$(e2e_url LOTSE_MIGRATIONS_DATABASE_URL)
docker compose exec -T postgres psql -q -v ON_ERROR_STOP=1 -U postgres -d postgres -c "SET client_min_messages = warning" \
  -c "DROP DATABASE IF EXISTS $DB WITH (FORCE)" -c "CREATE DATABASE $DB" > /dev/null
uv run alembic -c backend/alembic.ini upgrade head > /dev/null
uv run python -m lotse.seed > /dev/null

# As in the cluster: the API under /api, tokens issued for the console's own origin.
export LOTSE_API_PREFIX=/api
export LOTSE_OIDC_ISSUER=http://localhost:5173/auth/realms/lotse
if [ "$MODELS" = stub ]; then
  export LOTSE_EMBED_BASE_URL=http://127.0.0.1:11500/v1
  export LOTSE_LLM_PROVIDERS='{"ollama": {"base_url": "http://127.0.0.1:11500/v1"}}'
fi

mkdir -p "$LOGS"
pids=()
cleanup() {
  for pid in "${pids[@]}"; do kill "$pid" 2> /dev/null || true; done
  wait 2> /dev/null || true
  docker rm -f lotse-e2e-console lotse-e2e-ingress > /dev/null 2>&1 || true
}
trap cleanup EXIT

if [ "$MODELS" = stub ]; then
  uv run python backend/tests/stub_models.py --port 11500 > "$LOGS/stub.log" 2>&1 &
  pids+=($!)
fi
uv run uvicorn lotse.main:create_app --factory --port 8000 --log-config backend/logging.json \
  > "$LOGS/api.log" 2>&1 &
pids+=($!)
uv run python -m lotse.worker > "$LOGS/worker.log" 2>&1 &
pids+=($!)

# Uploads go from the browser straight to the object store, so the CSP names its origin.
objects=$(value LOTSE_S3_ENDPOINT_URL)
docker run -d --name lotse-e2e-console --read-only --tmpfs /tmp \
  --tmpfs /etc/nginx/conf.d:uid=101,gid=101 -e LOTSE_CONNECT_SRC="${objects%/}" \
  -p 127.0.0.1:18080:8080 "$IMAGE" > /dev/null
docker run -d --name lotse-e2e-ingress --network host \
  -v "$ROOT/console/e2e/ingress.conf:/etc/nginx/conf.d/default.conf:ro" "$NGINX" > /dev/null

if [ "$MODELS" = stub ]; then wait_for_port 11500 "the model stub"; fi
wait_for http://localhost:5173/ "the console"
wait_for http://localhost:5173/api/healthz "the API"
wait_for http://localhost:5173/auth/realms/lotse/.well-known/openid-configuration "Keycloak"

E2E_PASSWORD=$(value LOTSE_DEMO_PASSWORD)
export E2E_PASSWORD E2E_MODELS="$MODELS"
(cd console && npx playwright test "$@")
