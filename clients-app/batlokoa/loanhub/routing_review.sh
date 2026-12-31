#!/bin/sh
# Disposable CI ONLY. No host port, no public DNS/ACME, no credentials.
set -eu
test "${GITHUB_ACTIONS:-}" = true
cd "$(dirname "$0")/.."
work=$(realpath "${1:?Staged build directory required}")
tag=${2:?Supply a unique CI review identifier}
case "$tag" in *[!a-zA-Z0-9_-]*|'') echo "Invalid isolated review ID" >&2; exit 1;; esac
prefix="batlokoa-review-$tag"
network="$prefix-network"
route="$work/review-route"
mkdir "$route"
# Validate the exact deployment reference without starting it or requesting TLS.
docker run --rm --network none -v "$PWD/loanhub/Caddyfile.example:/review/Caddyfile:ro" \
  caddy:2-alpine caddy adapt --config /review/Caddyfile --adapter caddyfile --validate >/dev/null
# Explicit HTTP only in the local test config; live host matching is tested
# using a private Host header, not DNS. No ACME or certificate issuance.
sed 's/^batlokoa\.co\.ls {/http:\/\/batlokoa.co.ls {/' loanhub/Caddyfile.example > "$route/known-good"
grep -q '^http://batlokoa.co.ls {' "$route/known-good"
cp "$route/known-good" "$route/Caddyfile"
cleanup() {
  for app in router company borrower gateway; do
    docker rm -f "$prefix-$app" >/dev/null 2>&1 || true
  done
  docker network rm "$network" >/dev/null 2>&1 || true
}
# Refuse to collide with any existing resource.
for app in router company borrower gateway; do
  if docker container inspect "$prefix-$app" >/dev/null 2>&1; then exit 1; fi
done
if docker network inspect "$network" >/dev/null 2>&1; then exit 1; fi
docker network create --internal "$network" >/dev/null
trap cleanup EXIT
test "$(docker network inspect -f '{{.Internal}}' "$network")" = true
for app in company borrower; do
  docker run -d --name "$prefix-$app" --network "$network" --network-alias "$app" \
    "batlokoa-$app:review" >/dev/null
done
docker run -d --name "$prefix-gateway" --network "$network" --network-alias gateway \
  --read-only --cap-drop ALL --security-opt no-new-privileges=true \
  -e LOANHUB_BATLOKOA_COMPANY_ID=00000000-0000-4000-8000-000000000001 batlokoa-gateway:review >/dev/null
docker run -d --name "$prefix-router" --network "$network" --network-alias router \
  -v "$route:/review:ro" caddy:2-alpine caddy run --config /review/Caddyfile --adapter caddyfile >/dev/null
for app in router company borrower gateway; do
  test "$(docker inspect -f '{{len .HostConfig.PortBindings}}' "$prefix-$app")" = 0
  test "$(docker inspect -f '{{len .NetworkSettings.Networks}}' "$prefix-$app")" = 1
done
company_sha=$(sha256sum "$work/build/company/main.dart.js" | cut -d' ' -f1)
borrower_sha=$(sha256sum "$work/build/borrower/main.dart.js" | cut -d' ' -f1)
logo_sha=$(sha256sum assets/branding/batlokoa_logo.webp | cut -d' ' -f1)
probe() {
  docker run --rm --network "$network" --read-only --cap-drop ALL \
    -v "$PWD/loanhub/routing_probe.py:/review.py:ro" \
    -e COMPANY_SHA="$company_sha" -e BORROWER_SHA="$borrower_sha" -e LOGO_SHA="$logo_sha" \
    python:3.12-slim python -B /review.py "$1"
}
probe normal
# Rehearse a routing failure and restore the exact saved local config.
sed 's/reverse_proxy borrower:8080/reverse_proxy company:8080/' "$route/known-good" > "$route/Caddyfile"
docker exec "$prefix-router" caddy reload --config /review/Caddyfile --adapter caddyfile
probe rollback-check
cp "$route/known-good" "$route/Caddyfile"
docker exec "$prefix-router" caddy reload --config /review/Caddyfile --adapter caddyfile
probe normal
cmp "$route/known-good" "$route/Caddyfile"
echo "Isolated routing rollback rehearsal passed; no production route was changed"
