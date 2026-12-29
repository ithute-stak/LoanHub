#!/bin/sh
# Offline build from pre-populated toolchain caches. Never publish or start a service.
set -eu
cd "$(dirname "$0")/.."
test -d "${BATLOKOA_WHEELS:?Supply a reviewed local Python wheel directory}"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
python3 -B -m loanhub.stage "$work"
cd "$work"
flutter pub get --offline
flutter analyze --no-pub --no-fatal-infos
flutter test --no-pub
flutter build web --release --no-pub --no-web-resources-cdn --target lib/company_web.dart \
  --dart-define=STAFF_LENDING_ENABLED=true --output build/company
# Upstream web/index.html uses a literal base, not Flutter's template variable.
python3 - <<'PY'
from pathlib import Path
index = Path("web/index.html")
html = index.read_text()
if html.count('<base href="/">') != 1:
    raise SystemExit("Unexpected web template")
index.write_text(html.replace('<base href="/">', '<base href="/borrower/">'))
PY
flutter build web --release --no-pub --no-web-resources-cdn --target lib/borrower_web.dart --output build/borrower
cd - >/dev/null
for app in company borrower; do
  test -s "$work/build/$app/main.dart.js"
  mkdir -p "$work/$app/build" "$work/$app/deploy"
  cp "$work/Dockerfile.web" "$work/$app/"
  cp "$work/deploy/nginx.conf" "$work/$app/deploy/"
  cp -R "$work/build/$app" "$work/$app/build/web"
  docker build --network=none --pull=false -f "$work/$app/Dockerfile.web" -t "batlokoa-$app:review" "$work/$app"
done
mkdir "$work/gateway/wheels"
cp "$BATLOKOA_WHEELS"/*.whl "$work/gateway/wheels/"
docker build --network=none --pull=false -t batlokoa-gateway:review -f loanhub/Dockerfile "$work/gateway"
