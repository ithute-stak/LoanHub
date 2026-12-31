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
if docker container inspect "$db" >/dev/null 2>&1; then
  rmdir "$root"
  exit 1
fi
cleanup() {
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
docker run --rm --pull=never --network "container:$db" --read-only --cap-drop ALL \
  --security-opt no-new-privileges=true \
  --mount "type=bind,src=$PWD/loanhub,dst=/review,readonly" \
  --mount "type=bind,src=$root/client,dst=/review-fixtures,readonly" \
  --mount "type=bind,src=$root/client/customer,dst=/run/secrets/batlokoa-customer,readonly" \
  --mount "type=bind,src=$root/client/staff,dst=/run/secrets/batlokoa-staff,readonly" \
  -e PYTHONPATH=/srv:/deps -e LOANHUB_BATLOKOA_COMPANY_ID=00000000-0000-4000-8000-000000000002 \
  batlokoa-gateway:review python -B /review/container_tls_review.py verify /review-fixtures
