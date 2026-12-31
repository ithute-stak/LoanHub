#!/bin/sh
# Disposable branch-only CI: no host port, external network, or real credentials.
set -eu
test "${GITHUB_ACTIONS:-}" = true
cd "$(dirname "$0")/.."
work=$(realpath "${1:?Staged review directory required}")
tag=${2:?Unique CI review identifier required}
case "$tag" in *[!a-zA-Z0-9_-]*|'') exit 1;; esac
case "$work" in "${RUNNER_TEMP:?}"/batlokoa-review.*) ;; *) exit 1;; esac
test -d "$work/gateway"
test -n "$(id -u)" && test "$(id -u)" -ne 0
root=$(mktemp -d "$work/container-tls.XXXXXXXX")
db="batlokoa-tls-$tag"
runtime="batlokoa-startup-$tag"
if docker container inspect "$db" >/dev/null 2>&1 ||
   docker container inspect "$runtime" >/dev/null 2>&1; then
  rmdir "$root"
  exit 1
fi
cleanup() {
  docker rm -fv "$runtime" >/dev/null 2>&1 || true
  docker rm -fv "$db" >/dev/null 2>&1 || true
  # Only the randomly created fixture directory contains these synthetic keys.
  sudo rm -rf -- "$root"
}
trap cleanup EXIT
docker image inspect batlokoa-gateway:review postgres:16-bookworm >/dev/null
# Generate material in the already built gateway image, never on a live host.
# Mount only the pinned migrations, review sources and an empty output folder.
# No production environment variables or default host credentials are passed.
docker run --rm --pull=never --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges=true --user "$(id -u):$(id -g)" \
  --mount "type=bind,src=$PWD/loanhub,dst=/review,readonly" \
  --mount "type=bind,src=$PWD/backend/migrations,dst=/migrations,readonly" \
  --mount "type=bind,src=$root,dst=/fixture" \
  -e PYTHONPATH=/srv:/deps batlokoa-gateway:review \
  python -B /review/container_tls_review.py prepare /fixture /migrations /srv/backend/app/staff_session_schema.sql
# Resolve the inactive example from a clean environment, with synthetic
# digest-shaped references (not pulled/started) and the disposable mount
# paths. Require the explicit profile, tenant and all distinct images/mounts.
config="$PWD/loanhub/compose.independent.example.yaml"
if env -i PATH="$PATH" HOME="$HOME" docker compose --env-file /dev/null \
     --project-directory "$root" -f "$config" --profile independent-review \
     config --format json >/dev/null 2>&1; then
  echo "Independent configuration accepted absent required parameters" >&2
  exit 1
fi
env -i PATH="$PATH" HOME="$HOME" \
  BATLOKOA_COMPANY_IMAGE="batlokoa-company@sha256:$(printf '%064d' 1)" \
  BATLOKOA_BORROWER_IMAGE="batlokoa-borrower@sha256:$(printf '%064d' 2)" \
  BATLOKOA_GATEWAY_IMAGE="batlokoa-gateway@sha256:$(printf '%064d' 3)" \
  BATLOKOA_COMPANY_ID=00000000-0000-4000-8000-000000000002 \
  BATLOKOA_CUSTOMER_MOUNT="$root/client/customer" BATLOKOA_STAFF_MOUNT="$root/client/staff" \
  docker compose --env-file /dev/null --project-directory "$root" -f "$config" \
  --profile independent-review config --format json > "$root/independent.json"
python3 -B loanhub/independent_config_review.py < "$root/independent.json"
# Distinct ownership/read-only mount sets: no admin password or DB server key
# enters the gateway runtime. The database writes only to its disposable tmpfs.
pg_uid=$(docker run --rm --pull=never --network none --entrypoint id postgres:16-bookworm -u postgres)
pg_gid=$(docker run --rm --pull=never --network none --entrypoint id postgres:16-bookworm -g postgres)
case "$pg_uid:$pg_gid" in *[!0-9:]*|0:*|*:0|:*) exit 1;; esac
sudo chown -R "$pg_uid:$pg_gid" "$root/db"
sudo chown -R 10001:10001 "$root/client"
docker run -d --pull=never --name "$db" --network none \
  --add-host batlokoa-tls-review:127.0.0.1 --add-host batlokoa-tls-other:127.0.0.1 \
  --tmpfs /var/lib/postgresql/data:rw,nosuid,nodev,mode=0700 \
  --mount "type=bind,src=$root/db,dst=/docker-entrypoint-initdb.d,readonly" \
  -e POSTGRES_USER=batlokoa_tls_owner -e POSTGRES_DB=batlokoa_tls_review \
  -e POSTGRES_PASSWORD_FILE=/docker-entrypoint-initdb.d/admin-password \
  -e "POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256 --auth-local=trust" \
  postgres:16-bookworm >/dev/null
test "$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$db")" = none
test "$(docker inspect -f '{{len .HostConfig.PortBindings}}' "$db")" = 0
# No host ports, shared loopback only; the final port is distinct from the
# socket-only temporary init server. Check readiness without any admin access.
attempt=0
until docker exec "$db" pg_isready -h 127.0.0.1 -p 55440 -d batlokoa_tls_review -t 1 >/dev/null 2>&1; do
  attempt=$((attempt + 1))
  if [ "$attempt" -ge 45 ] || [ "$(docker inspect -f '{{.State.Running}}' "$db")" != true ]; then
    echo "Disposable database TLS listener did not start" >&2
    # Startup errors only; never dump SQL statements, passwords or key data.
    docker logs --tail 70 "$db" 2>&1 | grep -E ' (FATAL|ERROR|PANIC):|^psql:.*ERROR:' |
      sed -E 's/[A-Za-z0-9_-]{32,}/[redacted]/g' || true
    exit 1
  fi
  sleep 1
done
# Reuse the DB's network namespace, which has only lo and two fixture aliases.
# The real gateway image's UID, filesystem read-only, seccomp, capability and
# privilege constraints are mandatory; the Python probe checks these in process.
gateway_review() {
  mode=$1
  shift
  docker run --rm --pull=never --network "container:$db" --read-only --cap-drop ALL \
    --security-opt no-new-privileges=true \
    --mount "type=bind,src=$PWD/loanhub,dst=/review,readonly" \
    --mount "type=bind,src=$root/client,dst=/review-fixtures,readonly" \
    --mount "type=bind,src=$root/client/customer,dst=/run/secrets/batlokoa-customer,readonly" \
    --mount "type=bind,src=$root/client/staff,dst=/run/secrets/batlokoa-staff,readonly" \
    "$@" -e PYTHONPATH=/srv:/deps \
    -e LOANHUB_BATLOKOA_COMPANY_ID=00000000-0000-4000-8000-000000000002 \
    batlokoa-gateway:review python -B /review/container_tls_review.py "$mode" /review-fixtures
}
gateway_review verify
# Three separate docker run invocations; the first process exits before the
# next starts. Preserve only synthetic cookies/grant as an ephemeral client
# artifact, never printed to logs or copied into the release image.
umask 077
gateway_review handoff-issue > "$root/handoff.json"
test -s "$root/handoff.json"
sudo chown 10001:10001 "$root/handoff.json"
# Use separate explicit calls for the two consumers; fixture stays read-only.
for phase in handoff-revoke handoff-deny; do
  docker run --rm --pull=never --network "container:$db" --read-only --cap-drop ALL \
    --security-opt no-new-privileges=true \
    --mount "type=bind,src=$PWD/loanhub,dst=/review,readonly" \
    --mount "type=bind,src=$root/client,dst=/review-fixtures,readonly" \
    --mount "type=bind,src=$root/client/customer,dst=/run/secrets/batlokoa-customer,readonly" \
    --mount "type=bind,src=$root/client/staff,dst=/run/secrets/batlokoa-staff,readonly" \
    --mount "type=bind,src=$root/handoff.json,dst=/handoff.json,readonly" \
    -e PYTHONPATH=/srv:/deps -e LOANHUB_BATLOKOA_COMPANY_ID=00000000-0000-4000-8000-000000000002 \
    batlokoa-gateway:review python -B /review/container_tls_review.py "$phase" /review-fixtures /handoff.json
done
# Rehearse the actual explicit Uvicorn startup command, never Compose up.
# The image's default must remain the disabled factory. No test sources or
# synthetic client handoff are mounted into this actual runtime process.
docker image inspect -f '{{json .Config.Cmd}}' batlokoa-gateway:review |
  python3 -c 'import json,sys; assert json.load(sys.stdin)[3] == "loanhub.gateway:create_app"'
docker run -d --pull=never --name "$runtime" --network "container:$db" \
  --read-only --user 10001:10001 --cap-drop ALL --security-opt no-new-privileges=true \
  --mount "type=bind,src=$root/client/customer,dst=/run/secrets/batlokoa-customer,readonly" \
  --mount "type=bind,src=$root/client/staff,dst=/run/secrets/batlokoa-staff,readonly" \
  -e LOANHUB_BATLOKOA_COMPANY_ID=00000000-0000-4000-8000-000000000002 \
  batlokoa-gateway:review python -m uvicorn loanhub.customer_bootstrap:create_combined_app \
  --factory --host 0.0.0.0 --port 8000 --no-proxy-headers --workers 1 >/dev/null
test "$(docker inspect -f '{{len .HostConfig.PortBindings}}' "$runtime")" = 0
attempt=0
until docker exec "$runtime" python -B -c '
from http.client import HTTPConnection
c = HTTPConnection("127.0.0.1", 8000, timeout=2)
c.request("GET", "/healthz")
r = c.getresponse()
assert r.status == 200
r.read()
for path in ("/api/v1/payments/intents", "/api/v1/loans/applications"):
    c.request("POST", path)
    r = c.getresponse()
    assert r.status == 503
    r.read()
c.close()
' >/dev/null 2>&1; do
  attempt=$((attempt + 1))
  if [ "$attempt" -ge 20 ] || [ "$(docker inspect -f '{{.State.Running}}' "$runtime")" != true ]; then
    echo "Explicit packaged startup or financial guard probe failed" >&2
    exit 1
  fi
  sleep 1
done
docker stop -t 10 "$runtime" >/dev/null
# Uvicorn may re-raise SIGTERM after its graceful lifecycle shutdown. Reject
# SIGKILL/other exits, OOM and daemon errors, and require lifecycle evidence.
test "$(docker inspect -f '{{.State.Running}} {{.State.OOMKilled}}' "$runtime")" = "false false"
case "$(docker inspect -f '{{.State.ExitCode}}' "$runtime")" in 0|143) ;; *) exit 1;; esac
docker logs "$runtime" 2>&1 | grep -q 'Application shutdown complete'
echo "Explicit packaged Uvicorn startup, HTTP health, financial guards and graceful stop verified"
