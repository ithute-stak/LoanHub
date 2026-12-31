#!/bin/sh
# Offline build from pre-populated toolchain caches. Never publish or start a service.
set -eu
cd "$(dirname "$0")/.."
test -d "${BATLOKOA_WHEELS:?Supply a reviewed local Python wheel directory}"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
python3 -B -m loanhub.stage "$work"
sh loanhub/compile_web.sh "$work"
python3 -B -m loanhub.web_build "$work/build"
sh loanhub/package_review.sh "$work" "$BATLOKOA_WHEELS"
