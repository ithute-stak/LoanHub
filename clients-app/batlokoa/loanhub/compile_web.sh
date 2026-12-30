#!/bin/sh
# Shared compile gate; use only a disposable, manifest-staged directory.
# Dependency and Flutter engine caches must be available before offline execution.
set -eu
cd "${1:?Supply a staged build directory}"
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
