#!/bin/sh
# Package two already-compiled, manifest-staged portals and the gateway.
# Requires local reviewed base images and a wheel cache; never publish or start.
set -eu
cd "$(dirname "$0")/.."
work=$(realpath "${1:?Staged build directory required}")
wheels=$(realpath "${2:?Reviewed local wheel cache required}")
test -d "$wheels"
python3 -B -m loanhub.web_build "$work/build"
for base in nginx:stable-alpine python:3.12-slim; do
  docker image inspect "$base" >/dev/null
done
for app in company borrower; do
  mkdir -p "$work/$app/build" "$work/$app/deploy"
  cp "$work/Dockerfile.web" "$work/$app/"
  cp "$work/review-nginx/$app.conf" "$work/$app/deploy/nginx.conf"
  cp -R "$work/build/$app" "$work/$app/build/web"
  docker build --network=none --pull=false -f "$work/$app/Dockerfile.web" -t "batlokoa-$app:review" "$work/$app"
done
mkdir "$work/gateway/wheels"
cp "$wheels"/*.whl "$work/gateway/wheels/"
docker build --network=none --pull=false -t batlokoa-gateway:review -f loanhub/Dockerfile "$work/gateway"
