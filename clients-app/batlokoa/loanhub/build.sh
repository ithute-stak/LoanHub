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
  --dart-define=STAFF_LENDING_ENABLED=true \
  --dart-define=OWNER_ACCESS_INBOX_ENABLED=true \
  --dart-define=OWNER_ATTENDANCE_REPORTS_ENABLED=true \
  --dart-define=OWNER_WORK_ROSTER_ENABLED=true \
  --dart-define=OWNER_WORK_SHIFTS_ENABLED=true \
  --dart-define=STAFF_ATTENDANCE_INBOX_ENABLED=true \
  --dart-define=OWNER_ATTENDANCE_ALERTS_ENABLED=true --output build/company
cp borrower-index.html web/index.html
flutter build web --release --no-pub --no-web-resources-cdn --target lib/borrower_web.dart --output build/borrower
cd - >/dev/null
python3 -B -m loanhub.web_build "$work/build"
for app in company borrower; do
  mkdir -p "$work/$app/build" "$work/$app/deploy"
  cp "$work/Dockerfile.web" "$work/$app/"
  cp "$work/review-nginx/$app.conf" "$work/$app/deploy/nginx.conf"
  cp -R "$work/build/$app" "$work/$app/build/web"
  docker build --network=none --pull=false -f "$work/$app/Dockerfile.web" -t "batlokoa-$app:review" "$work/$app"
done
mkdir "$work/gateway/wheels"
cp "$BATLOKOA_WHEELS"/*.whl "$work/gateway/wheels/"
docker build --network=none --pull=false -t batlokoa-gateway:review -f loanhub/Dockerfile "$work/gateway"
