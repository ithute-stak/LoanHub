#!/bin/sh
# Offline build from pre-populated toolchain caches. Never publish or start a service.
set -eu
cd "$(dirname "$0")/.."
python3 -B loanhub/verify_import.py
test -d "${BATLOKOA_WHEELS:?Supply a reviewed local Python wheel directory}"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp -R lib assets test web pubspec.yaml analysis_options.yaml "$work/"
cp loanhub/budget_preview.dart "$work/lib/"
cp loanhub/budget_preview_test.dart "$work/test/"
(cd "$work" && git apply -) < loanhub/registration.patch
cd "$work"
flutter pub get --offline
flutter analyze --no-pub --no-fatal-infos
flutter test --no-pub
flutter build web --release --no-pub --target lib/company_web.dart \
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
flutter build web --release --no-pub --target lib/borrower_web.dart --output build/borrower
cd - >/dev/null
for app in company borrower; do
  test -s "$work/build/$app/main.dart.js"
  mkdir -p "$work/$app/build" "$work/$app/deploy"
  cp Dockerfile.web "$work/$app/"
  cp deploy/nginx.conf "$work/$app/deploy/"
  cp -R "$work/build/$app" "$work/$app/build/web"
  docker build --network=none --pull=false -f "$work/$app/Dockerfile.web" -t "batlokoa-$app:review" "$work/$app"
done
mkdir -p "$work/gateway/loanhub"
cp loanhub/gateway.py loanhub/budget.py "$work/gateway/loanhub/"
mkdir -p "$work/gateway/backend/app" "$work/gateway/wheels"
cp "$BATLOKOA_WHEELS"/*.whl "$work/gateway/wheels/"
cp backend/requirements.txt "$work/gateway/backend/"
# Copy only gateway sources recorded in the verified upstream manifest.
python3 - "$work/gateway" <<'PYTHON'
from pathlib import Path
import shutil, sys
for line in Path("loanhub/upstream.sha256").read_text().splitlines():
    name = line.split("  ", 1)[1]
    if name.startswith("backend/app/"):
        dest = Path(sys.argv[1]) / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(name, dest)
PYTHON
docker build --network=none --pull=false -t batlokoa-gateway:review -f loanhub/Dockerfile "$work/gateway"
