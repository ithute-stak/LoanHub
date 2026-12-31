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
router="batlokoa-https-router-$tag"
company="batlokoa-https-company-$tag"
borrower="batlokoa-https-borrower-$tag"
# Never remove or reuse pre-existing container names.
for name in "$db" "$runtime" "$router" "$company" "$borrower"; do
  if docker container inspect "$name" >/dev/null 2>&1; then
    rmdir "$root"
    exit 1
  fi
done
cleanup() {
  for name in "$router" "$borrower" "$company" "$runtime" "$db"; do
    docker rm -fv "$name" >/dev/null 2>&1 || true
  done
  # Only the randomly created fixture directory contains these synthetic keys.
  sudo rm -rf -- "$root"
}
trap cleanup EXIT
docker image inspect batlokoa-gateway:review batlokoa-company:review batlokoa-borrower:review \
  postgres:16-bookworm caddy:2-alpine python:3.12-slim >/dev/null
gateway_image=$(docker image inspect -f '{{.Id}}' batlokoa-gateway:review)
company_image=$(docker image inspect -f '{{.Id}}' batlokoa-company:review)
borrower_image=$(docker image inspect -f '{{.Id}}' batlokoa-borrower:review)
router_image=$(docker image inspect -f '{{.Id}}' caddy:2-alpine)
probe_image=$(docker image inspect -f '{{.Id}}' python:3.12-slim)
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
# A fresh independent proof is reserved for the real HTTP logout and
# restart review. Private handoff contains synthetic client credentials only.
gateway_review http-issue > "$root/http-handoff.json"
test -s "$root/http-handoff.json"
sudo chown 10001:10001 "$root/http-handoff.json"

# Rehearse the actual explicit Uvicorn startup command, never Compose up.
# The image's default must remain the disabled factory. No test sources or
# synthetic client handoff are mounted into this actual runtime process.
docker image inspect -f '{{json .Config.Cmd}}' batlokoa-gateway:review |
  python3 -c 'import json,sys; assert json.load(sys.stdin)[3] == "loanhub.gateway:create_app"'
start_gateway() {
  customer_variant=${1:-customer}
  staff_variant=${2:-staff}
  docker run -d --pull=never --name "$runtime" --network "container:$db" \
    --read-only --user 10001:10001 --cap-drop ALL --security-opt no-new-privileges=true \
    --mount "type=bind,src=$root/client/$customer_variant,dst=/run/secrets/batlokoa-customer,readonly" \
    --mount "type=bind,src=$root/client/$staff_variant,dst=/run/secrets/batlokoa-staff,readonly" \
    -e LOANHUB_BATLOKOA_COMPANY_ID=00000000-0000-4000-8000-000000000002 \
    "$gateway_image" python -m uvicorn loanhub.customer_bootstrap:create_admitted_combined_app \
    --factory --host 0.0.0.0 --port 8000 --no-proxy-headers --workers 1 --lifespan on >/dev/null
  test "$(docker inspect -f '{{len .HostConfig.PortBindings}}' "$runtime")" = 0
  test "$(docker inspect -f '{{.Image}}' "$runtime")" = "$gateway_image"
}
stop_gateway() {
  docker stop -t 10 "$runtime" >/dev/null
  # Uvicorn may re-raise SIGTERM after its graceful lifecycle shutdown.
  test "$(docker inspect -f '{{.State.Running}} {{.State.OOMKilled}}' "$runtime")" = "false false"
  case "$(docker inspect -f '{{.State.ExitCode}}' "$runtime")" in 0|143) ;; *) exit 1;; esac
  docker logs "$runtime" 2>&1 | grep -q 'Application shutdown complete'
  docker logs "$runtime" 2>&1 | grep -q 'Independent read-only storage admission passed'
  docker rm "$runtime" >/dev/null
}
reject_startup() {
  start_gateway "$1" "$2"
  attempt=0
  while [ "$(docker inspect -f '{{.State.Running}}' "$runtime")" = true ]; do
    attempt=$((attempt + 1))
    if [ "$attempt" -ge 30 ]; then
      echo "An unadmitted runtime did not fail startup" >&2
      exit 1
    fi
    sleep 1
  done
  test "$(docker inspect -f '{{.State.ExitCode}}' "$runtime")" != 0
  # A catalog or connection gate must reject with one sanitized message;
  # an unrelated startup crash must not count as a passing negative case.
  docker logs "$runtime" 2>&1 | grep -q 'Independent storage admission failed'
  if docker logs "$runtime" 2>&1 | grep -q 'Independent read-only storage admission passed'; then
    echo "An unapproved runtime passed storage admission" >&2
    exit 1
  fi
  docker rm "$runtime" >/dev/null
}
reject_startup missing-customer-schema staff
reject_startup unapproved-role staff
reject_startup customer missing-staff-schema
reject_startup wrong-password staff
echo "Packaged startup denied missing customer/staff schema, unapproved role and bad storage credential"
start_gateway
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
# Join the independently packaged static portals and Caddy into the same
# network-none namespace as the gateway and disposable TLS database. Caddy is
# configured for a local nonprivileged TLS port and an explicit synthetic cert;
# no public DNS, ACME, host port, externally reachable network, or live origin.
python3 -B loanhub/routed_tls_review.py render loanhub/Caddyfile.example \
  "$work/review-nginx/borrower.conf" "$root/router"
sudo chown -R 10002:10002 "$root/router"
sudo chown -R 10001:10001 "$root/probe"
docker run -d --pull=never --name "$company" --network "container:$db" --no-healthcheck \
  "$company_image" >/dev/null
# Keep the exact packaged borrower assets and Nginx configuration, changing
# only its listener to 8081 because the two images share loopback here.
# Bypass the stock entrypoint's optional config rewrite for this review.
docker run -d --pull=never --name "$borrower" --network "container:$db" --no-healthcheck \
  --mount "type=bind,src=$root/router/borrower.conf,dst=/etc/nginx/conf.d/default.conf,readonly" \
  --entrypoint nginx "$borrower_image" -g 'daemon off;' >/dev/null
# The official Caddy binary may carry the NET_BIND_SERVICE file
# capability. Keep only that bounding capability so the non-root binary
# can execute; no-new-privileges, read-only mounts and loopback-only apply.
docker run -d --pull=never --name "$router" --network "container:$db" --read-only \
  --user 10002:10002 --cap-drop ALL --cap-add NET_BIND_SERVICE --security-opt no-new-privileges=true \
  --tmpfs /data:rw,nosuid,nodev,mode=0700,uid=10002,gid=10002 \
  --tmpfs /config:rw,nosuid,nodev,mode=0700,uid=10002,gid=10002 \
  --mount "type=bind,src=$root/router,dst=/review,readonly" \
  "$router_image" caddy run --config /review/Caddyfile --adapter caddyfile >/dev/null
db_id=$(docker inspect -f '{{.Id}}' "$db")
for name in "$company" "$borrower" "$router" "$runtime"; do
  test "$(docker inspect -f '{{len .HostConfig.PortBindings}}' "$name")" = 0
  case "$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$name")" in
    "container:$db"|"container:$db_id") ;; *) exit 1;;
  esac
done
test "$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$db")" = none
test "$(docker inspect -f '{{.Image}}' "$company")" = "$company_image"
test "$(docker inspect -f '{{.Image}}' "$borrower")" = "$borrower_image"
test "$(docker inspect -f '{{.Image}}' "$router")" = "$router_image"
company_sha=$(sha256sum "$work/build/company/main.dart.js" | cut -d' ' -f1)
borrower_sha=$(sha256sum "$work/build/borrower/main.dart.js" | cut -d' ' -f1)
logo_sha=$(sha256sum assets/branding/batlokoa_logo.webp | cut -d' ' -f1)
routed_probe() {
  docker run --rm --pull=never --network "container:$db" --read-only \
    --user 10001:10001 --cap-drop ALL --security-opt no-new-privileges=true \
    --mount "type=bind,src=$PWD/loanhub/routed_tls_review.py,dst=/review.py,readonly" \
    --mount "type=bind,src=$root/probe,dst=/trust,readonly" \
    --mount "type=bind,src=$root/http-handoff.json,dst=/handoff.json,readonly" \
    -e COMPANY_SHA="$company_sha" -e BORROWER_SHA="$borrower_sha" -e LOGO_SHA="$logo_sha" \
    "$probe_image" python -B /review.py "$1"
}
routed_probe initial
stop_gateway
routed_probe outage
start_gateway
routed_probe restart
stop_gateway
start_gateway
routed_probe replay
stop_gateway
# The local cookie revocation also denies use of its linked grant after
# recovery; the separate active (synthetic) staff record was not revoked.
docker run --rm --pull=never --network "container:$db" --read-only --cap-drop ALL \
  --security-opt no-new-privileges=true \
  --mount "type=bind,src=$PWD/loanhub,dst=/review,readonly" \
  --mount "type=bind,src=$root/client,dst=/review-fixtures,readonly" \
  --mount "type=bind,src=$root/client/customer,dst=/run/secrets/batlokoa-customer,readonly" \
  --mount "type=bind,src=$root/client/staff,dst=/run/secrets/batlokoa-staff,readonly" \
  --mount "type=bind,src=$root/http-handoff.json,dst=/handoff.json,readonly" \
  -e PYTHONPATH=/srv:/deps -e LOANHUB_BATLOKOA_COMPANY_ID=00000000-0000-4000-8000-000000000002 \
  "$gateway_image" python -B /review/container_tls_review.py http-deny /review-fixtures /handoff.json
echo "Explicit packaged Uvicorn startup, HTTP health, financial guards and graceful stop verified"
echo "Combined packaged HTTPS routing, outage/recovery, logout and restart replay denial verified"
