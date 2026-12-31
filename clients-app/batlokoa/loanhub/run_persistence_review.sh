#!/bin/sh
# Run ONLY in a fresh, no-network CI namespace. No external database URL.
set -eu
work=$(realpath "${1:?Supply a disposable persistence review workspace}")
python=${2:?Supply the reviewed Python virtualenv executable}
pgbin=$(realpath "${3:?Supply the PostgreSQL binaries}")
test -d "$work/gateway"
test -z "$(ip route show default)"
test -z "$(ip -6 route show default)"
test "$(ip -o link show | wc -l)" -eq 1
test "$(id -u)" -ne 0
if test "$#" -eq 6; then
  test "${GITHUB_ACTIONS:-}" = true
  export REVIEW_BROWSER_BUILD="$(realpath "$4")"
  export REVIEW_BROWSER_CHROME="$(realpath "$5")"
  export REVIEW_BROWSER_SCRIPTS="$(realpath "$6")"
  test -d "$REVIEW_BROWSER_BUILD/company"
  test -d "$REVIEW_BROWSER_BUILD/borrower"
  test -x "$REVIEW_BROWSER_CHROME"
  test -f "$REVIEW_BROWSER_SCRIPTS/browser_review.cjs"
elif test "$#" -ne 3; then
  exit 2
else
  unset REVIEW_BROWSER_BUILD REVIEW_BROWSER_CHROME REVIEW_BROWSER_SCRIPTS
fi
umask 077
cluster=$(mktemp -d "$work/postgres.XXXXXXXX")
socket="$cluster/socket"
mkdir "$socket"
cleanup() {
  if test -s "$cluster/data/postmaster.pid"; then
    "$pgbin/pg_ctl" -D "$cluster/data" -w -m immediate stop
  fi
  rm -rf "$cluster"
}
trap cleanup EXIT
"$pgbin/initdb" -D "$cluster/data" --no-locale --encoding=UTF8 \
  --auth-local=trust --auth-host=reject -U batlokoa_review
"$pgbin/pg_ctl" -D "$cluster/data" -l "$cluster/postgres.log" -w start \
  -o "-c listen_addresses='' -c unix_socket_directories='$socket' -c unix_socket_permissions=0700 -p 55439"
"$pgbin/createdb" -h "$socket" -p 55439 -U batlokoa_review batlokoa_review
export PERSISTENCE_REVIEW_SOCKET="$socket"
export PERSISTENCE_REVIEW_PGBIN="$pgbin"
export BATLOKOA_LINK_TEST_POSTGRES_URL="postgresql://batlokoa_review@/batlokoa_review?host=$socket&port=55439"
cd "$work/gateway"
# No preconfigured external schema or provisioned service. All migrations are
# executed inside the self-created cluster, which stays Unix-socket-only.
# The mandatory driver-TLS case opens a separate loopback-only disposable
# TLS listener in this same no-egress namespace, then destroys it.
if test "$#" -eq 6; then
  "$python" -B -m pytest -q -rA \
    test_persistent_review.py::test_customer_callback_restart_tenant_denial_and_revocation \
    test_persistent_review.py::test_existing_linked_grant_callback_restart_and_isolation \
    test_persistent_review.py::test_synthetic_payroll_browser_transport_and_staff_session_isolation \
    test_persistent_review.py::test_compiled_staff_directory_and_existing_identity_workflow \
    test_persistent_review.py::test_compiled_staff_lending_workspace_read_only_and_isolation \
    --junitxml="$cluster/results.xml"
else
  # The synthetic front-channel fixture is never packaged or exposed by
  # the runtime. Its contract is mandatory even in the non-browser job.
  "$python" -B -m unittest -v test_oidc_frontchannel_review
  "$python" -B -m pytest -q -rA \
    backend/tests/test_sessions_postgres.py \
    backend/tests/test_oidc_transaction_postgres.py \
    backend/tests/test_staff_session_store_postgres.py \
    backend/tests/test_phase38_session_route_postgres.py \
    test_persistent_review.py test_driver_tls_review.py --junitxml="$cluster/results.xml"
fi
"$python" - "$cluster/results.xml" "$#" <<'PYTEST_RESULT'
from xml.etree import ElementTree as ET
import sys
cases = ET.parse(sys.argv[1]).findall(".//testcase")
if sys.argv[2] == "6":
    assert len(cases) == 5 and {case.get("name") for case in cases} == {
        "test_customer_callback_restart_tenant_denial_and_revocation",
        "test_existing_linked_grant_callback_restart_and_isolation",
        "test_synthetic_payroll_browser_transport_and_staff_session_isolation",
        "test_compiled_staff_directory_and_existing_identity_workflow",
        "test_compiled_staff_lending_workspace_read_only_and_isolation"}, "Incomplete browser/persistence cases"
else:
    assert len(cases) >= 41
    assert {"test_existing_linked_grant_callback_restart_and_isolation",
            "test_linked_grant_concurrent_callbacks_share_authenticated_slot",
            "test_synthetic_payroll_browser_transport_and_staff_session_isolation",
            "test_compiled_staff_directory_and_existing_identity_workflow",
            "test_compiled_staff_lending_workspace_read_only_and_isolation",
            "test_integrated_grant_schema_preflight",
            "test_linked_runtime_role_denies_link_and_auth_schema_mutation",
            "test_quarantined_auth_backup_recovery_rejects_stale_credentials",
            "test_cross_driver_storage_pair_rejects_independent_database",
            "test_independent_staff_factory_without_attendance_release",
            "test_staff_mount_bootstrap_is_inert_and_pins_database_transport",
            "test_customer_mount_bootstrap_pins_both_storage_transports_without_activation",
            "test_physical_tls_drivers_restricted_combined_storage_restart_and_denial"} <= {
                case.get("name") for case in cases}, "Incomplete linked-grant regression cases"
assert not any(case.find("skipped") is not None for case in cases), "Session review cannot skip tests"
print(f"Verified {len(cases)} PostgreSQL integration cases without skips")
PYTEST_RESULT
