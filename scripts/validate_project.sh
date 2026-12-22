#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python}"
TEMP_ENV_CREATED=0

cleanup() {
  if [[ "$TEMP_ENV_CREATED" -eq 1 ]]; then
    rm -f "$ROOT_DIR/.env"
  fi
}
trap cleanup EXIT

bash "$ROOT_DIR/scripts/test_production_deploy_guard.sh"
"$PYTHON_BIN" -m unittest discover -s "$ROOT_DIR/tests" -p "test_registration_gate_recovery.py"

cd "$ROOT_DIR/apps/backend"
"$PYTHON_BIN" -m compileall -q .
"$PYTHON_BIN" -m pytest -q \
  tests/test_settlement_history.py \
  tests/test_settlement_review.py \
  tests/test_backend_import_smoke.py \
  tests/test_direct_loan_cdas_metadata.py \
  tests/test_completed_loan_overdue_state.py \
  tests/test_loan_folio_sequence.py \
  tests/test_complete_folio_book.py \
  tests/test_loan_portfolio_folio_frontend.py \
  tests/test_bank_submission_export.py \
  tests/test_legacy_bank_csv_zip.py \
  tests/test_legacy_bank_csv_import.py \
  tests/test_financial_books_reconciliation.py \
  tests/test_financial_books_period_movements.py \
  tests/test_employer_payroll_management.py \
  tests/test_credit_committee_underwriting.py \
  tests/test_credit_committee_source_safety.py \
  tests/test_internal_application_credit_committee_frontend.py \
  tests/test_collection_automation.py \
  tests/test_portfolio_risk_intelligence.py \
  tests/test_reconciliation_engine.py \
  tests/test_ai_intelligence_centre.py \
  tests/test_predictive_intelligence.py \
  tests/test_credit_loss_provisioning.py \
  tests/test_company_operations_phase1.py \
  tests/test_company_operations_phase2.py \
  tests/test_assisted_employer_details_frontend.py \
  tests/test_contract_collection_cost_clause.py \
  tests/test_optional_contract_mandate.py \
  tests/test_collection_charge_policy.py \
  tests/test_signed_contract_intake.py \
  tests/test_backdated_opening_adjustments.py \
  tests/test_external_debt_tracking.py \
  tests/test_experian_credit_bureau_contract.py \
  tests/test_experian_service.py \
  tests/test_credit_bureau_policy_service.py \
  tests/test_financial_and_tenant_invariants.py \
  tests/test_database_least_privilege_contract.py \
  tests/test_global_borrower_lookup_frontend.py \
  tests/test_global_borrower_history_print_frontend.py \
  tests/test_fullscreen_borrower_lookup_toolbar_frontend.py \
  tests/test_global_sticky_filter_rollout_frontend.py \
  tests/test_hrms_native_module.py \
  tests/test_hrms_hybrid_navigation_frontend.py \
  tests/test_company_workspace_navigation.py \
  tests/test_cdas_auth_session_negotiation.py \
  tests/test_cdas_company_configuration.py \
  tests/test_cdas_employee_verification.py \
  tests/test_cdas_read_operations.py \
  tests/test_cdas_write_operations.py \
  tests/test_cdas_request_safety.py \
  tests/test_cdas_operation_ledger.py \
  tests/test_cdas_phase2_frontend.py \
  tests/test_cdas_management_frontend.py \
  tests/test_cdas_loan_lifecycle_integration.py \
  tests/test_lending_integration_orchestration.py \
  tests/test_quick_loan_affordability_gate.py \
  tests/test_polyglot_work_sharing.py \
  tests/test_polyglot_runtime_router.py \
  tests/test_cdas_uat_helper.py
"$PYTHON_BIN" -m alembic heads

if [[ "${LOANHUB_VALIDATE_LIVE_MIGRATIONS:-false}" == "true" ]]; then
  echo "[LoanHub] Validating full Alembic upgrade against disposable PostgreSQL"
  "$PYTHON_BIN" -m alembic upgrade head
  current_revision="$("$PYTHON_BIN" -m alembic current | awk 'NF {print $1; exit}')"
  head_revision="$("$PYTHON_BIN" -m alembic heads | awk 'NF {print $1; exit}')"
  if [[ "$current_revision" != "$head_revision" ]]; then
    echo "[LoanHub] Migration verification failed: current=$current_revision head=$head_revision" >&2
    exit 1
  fi
  echo "[LoanHub] Alembic reached head: $head_revision"
fi

cd "$ROOT_DIR/apps/frontend"
pnpm typecheck
pnpm lint
pnpm build

cd "$ROOT_DIR"
if [[ ! -f .env ]]; then
  cp .env.example .env
  TEMP_ENV_CREATED=1
fi
LOANHUB_ENV_FILE=.env docker compose config >/dev/null
printf 'LoanHub project validation passed.\n'