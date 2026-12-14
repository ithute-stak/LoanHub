from __future__ import annotations

from collections.abc import Awaitable, Callable
import csv
import hashlib
from io import StringIO
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, File, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from sqlalchemy import or_, cast, String, text

from core.access_control import guard_company_configuration
from core.access_control import (
    COMPANY_MANAGEMENT_ROLES,
    LENDING_ROLES,
    TenantContext,
    assert_branch_scope,
    get_tenant_context,
    require_tenant_roles,
)
from database.models.audit_log import AuditLog
from database.models.cdas_bulk import CdasBulkDraft, CdasBulkConsent, CdasBulkResult
from services.cdas_bulk_summary_pdf import build_bulk_summary_pdf
from database.models.file_management import ManagedFile
from services.cdas_affordability_managed_consent_integrity import verify_managed_cdas_consent_bytes
from services.cdas_affordability_consent_policy import PURPOSE, consent_evidence_blockers
from types import SimpleNamespace
from database.models.company_staff import CompanyStaff
from database.models.company_client import CompanyBorrowerAccount
from services.company_client_service import company_client_or_404
from services.client_cdas_affordability_pdf import build_client_cdas_affordability_pdf
from services.file_service import store_bytes
from database.models.person import Person
from database.models.cdas_official import (
    CdasOfficialMandateEvent,
    CdasOfficialMandateState,
    CdasProviderOperation,
)
from database.models.client_loan_company import ClientCompanyLoan
from database.models.enums import LoanStatus, UserRole
from database.models.lending_operations import CDASDeductionMandate, CDASPayrollProfile
from database.models.origination import BorrowerEmploymentProfile
from database.models.professional_lending import DirectLoanApplication
from database.models.platform_cdas import PlatformCdasTransaction
from database.session import get_db
from database.config.config import settings
from integrations.cdas import CdasClient, CdasError, cdas_error_semantics
from integrations.cdas_contracts import (
    CdasLifecyclePayload,
    CdasModifyActivePayload,
    CdasSettlementPayload,
    cdas_reference_data,
)
from services.cdas_history_pdf import build_cdas_history_pdf
from services.cdas_historical_import import preview_cdas_history_csv, preview_cdas_history_file, reconcile_preview_rows
from database.models.cdas_historical import CdasHistoricalImportBatch, CdasHistoricalImportRow
from services.cdas_config_service import (
    configuration_summary,
    get_company_cdas_client,
    get_configuration,
    get_company_item_code,
    update_selected_environment,
    selected_profile,
)
from services.cdas_operation_ledger import (
    CdasDuplicateOperationError,
    CdasTrackedProviderError,
    execute_provider_operation,
    operation_summary,
    reconcile_provider_operation,
)
from services.cdas_request_budget import get_cdas_request_budget_status
from services.cdas_bulk_affordability import discover_candidates, planned_capacity, REQUEST_RESERVE, REQUESTS_PER_FULL_REPORT
from services.cdas_roster_intelligence import latest_roster_snapshot, sync_company_roster
from services.cdas_operations_kpis import build_cdas_operations_kpis
from services.cdas_operation_ledger import UNRESOLVED_OPERATION_STATES
from services.platform_cdas_service import (
    assert_live_credit_available,
    get_subscription as get_cdas_subscription,
    list_invoices as list_cdas_invoices,
    list_transactions as list_cdas_payg_transactions,
    record_successful_operation,
    request_subscription as request_cdas_subscription,
    require_approved_subscription as require_cdas_subscription,
    subscription_payload as cdas_subscription_payload,
)

router = APIRouter(prefix="/cdas", tags=["CDAS"])


class CdasConfigurationUpdateRequest(BaseModel):
    environment: Literal["test", "live"] = "test"
    enabled: bool = False
    base_url: str = Field(min_length=8, max_length=500)
    username: str = Field(min_length=1, max_length=200)
    item_code: str | None = Field(default=None, max_length=100)
    password: str | None = Field(default=None, max_length=500)
    clear_password: bool = False
    timeout_seconds: float = Field(default=20.0, ge=1, le=120)


class CdasEnvironmentSwitchRequest(BaseModel):
    environment: Literal["test", "live"]


class CdasEmployeeLookupRequest(BaseModel):
    employee_no: str = Field(min_length=1, max_length=100)


class CdasOwnDeductionLookupRequest(CdasEmployeeLookupRequest):
    deduction_status: int = Field(ge=1, le=10)


class CdasDeductionLifecycleRequest(CdasLifecyclePayload):
    confirmed: bool = False


class CdasModifyActiveDeductionRequest(CdasModifyActivePayload):
    confirmed: bool = False


class CdasSettleDeductionRequest(CdasSettlementPayload):
    confirmed: bool = False


class CdasLoanRegistrationConfirmRequest(BaseModel):
    deduction_amount: Decimal = Field(gt=Decimal("0"), max_digits=15, decimal_places=2)
    deduction_period: int | None = Field(default=None, gt=0, le=600)
    confirmed: bool = False
    borrower_consent: bool = False
    dynamic_top_up_consent: bool = False
    dynamic_top_up_maximum: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=15, decimal_places=2)


class CdasDirectEmployeeRegistrationRequest(BaseModel):
    employee_no: str = Field(min_length=1, max_length=100)
    deduction_amount: Decimal = Field(gt=Decimal("0"), max_digits=15, decimal_places=2)
    authorization_confirmed: bool = False
    confirmed: bool = False




class CdasLoanLifecycleConfirmRequest(BaseModel):
    request_type: Literal[3, 4, 6, 10]
    confirmed: bool = False


class CdasLinkedModifyRequest(BaseModel):
    total_installment: int = Field(gt=0)
    deduction_amount: Decimal = Field(gt=Decimal("0"), max_digits=15, decimal_places=2)
    principal_amount: Decimal = Field(gt=Decimal("0"), max_digits=15, decimal_places=2)
    effective_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    confirmed: bool = False


class CdasLinkedSettlementRequest(BaseModel):
    effective_date: str = Field(min_length=10, max_length=50)
    settlement_reason: Literal[1, 2, 3, 4]
    confirmed: bool = False


class CdasDocumentRequest(BaseModel):
    year: int = Field(ge=1, le=9999)
    month: int = Field(ge=1, le=12)
    document_type: int = Field(ge=1, le=2)


def _require_company_manager(context: TenantContext) -> None:
    if context.is_platform_admin or not context.company_id or not context.staff:
        raise HTTPException(status_code=403, detail="A company-scoped membership is required")
    require_tenant_roles(context, COMPANY_MANAGEMENT_ROLES)


def _require_lending_user(context: TenantContext) -> None:
    if context.is_platform_admin or not context.company_id or not context.staff:
        raise HTTPException(status_code=403, detail="A company-scoped membership is required")
    require_tenant_roles(context, LENDING_ROLES)


def _require_confirmed(confirmed: bool) -> None:
    if not confirmed:
        raise HTTPException(
            status_code=409,
            detail="Explicit confirmation is required for this CDAS state-changing action",
        )


def _cdas_http_error(exc: CdasError, *, operation: CdasProviderOperation | None = None) -> HTTPException:
    status = exc.status_code if 400 <= exc.status_code <= 599 else 502
    semantics = cdas_error_semantics(exc.status_code, exc.details if exc.details is not None else exc.message)
    detail: dict[str, Any] = {
        "provider": "CDAS",
        "code": exc.status_code,
        "provider_error_code": semantics["code"],
        "category": semantics["category"],
        "retryable": semantics["retryable"],
        "action": semantics["action"],
        "message": exc.message,
    }
    if operation is not None:
        detail["operation"] = operation_summary(operation)
    return HTTPException(status_code=status, detail=detail)


def _duplicate_operation_error(exc: CdasDuplicateOperationError) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "provider": "CDAS",
            "code": "CDAS_DUPLICATE_UNRESOLVED_OPERATION",
            "message": "An identical CDAS mutation is still unresolved. Reconcile it before submitting again.",
            "operation": operation_summary(exc.operation),
        },
    )


def _company_cdas_environment(db: Session, company_id: UUID) -> str:
    row = get_configuration(db, company_id)
    return str(row.environment or "test").strip().lower() if row else "test"


def _prepare_cdas_business_operation(
    db: Session,
    *,
    company_id: UUID,
    operation_type: str,
) -> str:
    environment = _company_cdas_environment(db, company_id)
    subscription = require_cdas_subscription(db, company_id=company_id)
    assert_live_credit_available(
        db,
        subscription=subscription,
        environment=environment,
        operation_type=operation_type,
    )
    return environment


def _record_cdas_business_operation(
    db: Session,
    *,
    context: TenantContext,
    environment: str,
    operation_type: str,
    source_reference: str | None = None,
) -> None:
    assert context.company_id is not None
    record_successful_operation(
        db,
        company_id=context.company_id,
        environment=environment,
        operation_type=operation_type,
        actor_user_id=context.user.id,
        billing_key=f"cdas-read:{uuid4().hex}",
        source_reference=source_reference,
        metadata={"request_origin": "tenant_user"},
    )


def _record_cdas_mutation_audit(
    db: Session,
    context: TenantContext,
    *,
    action: str,
    request_data: dict[str, Any],
    status: str,
    provider_data: dict[str, Any],
) -> None:
    """Best-effort audit record; audit persistence must not repeat a provider mutation."""

    try:
        db.add(
            AuditLog(
                user_id=context.user.id,
                company_id=context.company_id,
                branch_id=context.branch_id,
                action=action,
                table_name="cdas",
                entity_type="external_payroll_deduction",
                description="User-initiated CDAS deduction operation",
                actor_role=getattr(context.role, "value", str(context.role)),
                severity="info" if status == "success" else "warning",
                status=status,
                event_data={
                    "request": request_data,
                    "provider": provider_data,
                },
            )
        )
        db.commit()
    except Exception:
        db.rollback()


async def _execute_tracked_mutation(
    *,
    db: Session,
    context: TenantContext,
    client: CdasClient,
    operation_type: str,
    audit_action: str,
    provider_request: dict[str, Any],
    ledger_request: dict[str, Any],
    provider_call: Callable[[], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    assert context.company_id is not None
    environment = _company_cdas_environment(db, context.company_id)
    subscription = require_cdas_subscription(db, company_id=context.company_id)
    billing_operation = (
        "registration"
        if int(provider_request.get("RequestType") or 0) == 1
        else "settlement"
        if "settle" in operation_type
        else "modification"
        if "modify" in operation_type
        else "lifecycle"
    )
    assert_live_credit_available(
        db,
        subscription=subscription,
        environment=environment,
        operation_type=billing_operation,
    )
    try:
        result, operation = await execute_provider_operation(
            db,
            company_id=context.company_id,
            branch_id=context.branch_id,
            actor_user_id=context.user.id,
            environment=environment,
            operation_type=operation_type,
            request_snapshot=ledger_request,
            provider_call=provider_call,
        )
    except CdasDuplicateOperationError as exc:
        raise _duplicate_operation_error(exc) from exc
    except CdasTrackedProviderError as exc:
        _record_cdas_mutation_audit(
            db,
            context,
            action=audit_action,
            request_data=ledger_request,
            status="failed",
            provider_data={
                "code": exc.provider_error.status_code,
                "message": exc.provider_error.message,
                "operation": operation_summary(exc.operation),
            },
        )
        raise _cdas_http_error(exc.provider_error, operation=exc.operation) from exc

    record_successful_operation(
        db,
        company_id=context.company_id,
        environment=environment,
        operation_type=billing_operation,
        actor_user_id=context.user.id,
        billing_key=f"cdas-mutation:{operation.id}",
        source_reference=str(operation.id),
        metadata={"provider_operation_type": operation_type},
    )

    reconciled = False
    try:
        reconciled, operation = await reconcile_provider_operation(
            db,
            operation=operation,
            client=client,
        )
    except CdasError:
        # The provider already acknowledged the mutation. A failed read-back must
        # never turn that into a retryable write failure; the ledger remains in a
        # reconciliation-required state for a later explicit read-only check.
        db.refresh(operation)

    summary = operation_summary(operation)
    _record_cdas_mutation_audit(
        db,
        context,
        action=audit_action,
        request_data=ledger_request,
        status="success" if reconciled else "warning",
        provider_data={
            "response": result,
            "operation": summary,
            "reconciled": reconciled,
        },
    )
    return {
        "ok": True,
        "deduction": result,
        "reconciled": reconciled,
        "operation": summary,
    }


@router.get("/configuration")
def get_cdas_configuration(
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    guard_company_configuration(context)
    _require_company_manager(context)
    assert context.company_id is not None
    return configuration_summary(
        get_configuration(db, context.company_id),
        db=db,
        company_id=context.company_id,
    )


@router.post("/subscription")
def subscribe_to_cdas(
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    guard_company_configuration(context)
    _require_company_manager(context)
    assert context.company_id is not None
    row = request_cdas_subscription(
        db,
        company_id=context.company_id,
        requested_by_user_id=context.user.id,
    )
    return cdas_subscription_payload(row, db=db)


@router.put("/environment")
def switch_cdas_environment(
    payload: CdasEnvironmentSwitchRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_company_manager(context)
    if context.role != UserRole.COMPANY_OWNER:
        raise HTTPException(status_code=403, detail="Only the Loan Company Owner can switch CDAS between Test and Live.")
    assert context.company_id is not None
    try:
        row = update_selected_environment(
            db,
            company_id=context.company_id,
            configured_by_user_id=context.user.id,
            environment=payload.environment,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return configuration_summary(row, db=db, company_id=context.company_id)


@router.put("/configuration")
def reject_company_cdas_credentials(
    payload: CdasConfigurationUpdateRequest,
    context: TenantContext = Depends(get_tenant_context),
):
    guard_company_configuration(context)
    _require_company_manager(context)
    raise HTTPException(
        status_code=403,
        detail=(
            "CDAS credentials, Item Code and provider endpoints are controlled by the LoanHub Platform Owner. "
            "The Loan Company Owner may only switch the approved company between Test and Live."
        ),
    )


@router.post("/configuration/test")
async def reject_company_cdas_test(
    context: TenantContext = Depends(get_tenant_context),
):
    guard_company_configuration(context)
    _require_company_manager(context)
    raise HTTPException(
        status_code=403,
        detail="CDAS credential testing is controlled by the LoanHub Platform Owner.",
    )


@router.get("/reference-data")
def get_cdas_reference_data(
    context: TenantContext = Depends(get_tenant_context),
):
    """Return the official CDAS v1.5 codes and limits without contacting CDAS."""
    _require_lending_user(context)
    return cdas_reference_data()


@router.get("/readiness")
def cdas_production_readiness(
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_lending_user(context)
    assert context.company_id is not None

    row = get_configuration(db, context.company_id)
    summary = configuration_summary(row, db=db, company_id=context.company_id)
    environment = str(summary.get("environment") or "test")
    profile = selected_profile(db, context.company_id)
    budget = get_cdas_request_budget_status(
        db,
        company_id=context.company_id,
        environment=environment,
    )
    unresolved = (
        db.query(CdasProviderOperation)
        .filter(
            CdasProviderOperation.company_id == context.company_id,
            CdasProviderOperation.environment == environment,
            CdasProviderOperation.state.in_(UNRESOLVED_OPERATION_STATES),
        )
        .count()
    )

    checks: list[dict[str, Any]] = []

    def add_check(key: str, label: str, passed: bool, *, blocking: bool = True, detail: str | None = None) -> None:
        checks.append({
            "key": key,
            "label": label,
            "passed": bool(passed),
            "blocking": bool(blocking),
            "detail": detail,
        })

    subscription = summary.get("subscription") or {}
    selected_state = (summary.get("profiles") or {}).get(environment) or {}
    live_release = summary.get("live_release") or {}

    add_check("subscription", "Platform subscription approved", bool(subscription.get("approved")))
    add_check("profile", f"{environment.title()} credential profile configured", bool(selected_state.get("configured")))
    add_check("connection", f"{environment.title()} provider connection tested", selected_state.get("last_test_status") == "connected")
    add_check("item_code", "Company Item Code configured", bool(profile and str(profile.item_code or "").strip()))
    add_check("request_budget", "Provider request allowance available", int(budget.get("remaining") or 0) > 0, detail=f'{budget.get("remaining", 0)} of {budget.get("limit", 400)} requests remain today')
    add_check("mutation_reconciliation", "No unresolved CDAS mutations", unresolved == 0, detail=f"{unresolved} unresolved provider operation(s)")
    add_check(
        "shared_session",
        "Cross-worker session coordination enabled",
        bool(summary.get("shared_session_enabled")),
        blocking=environment == "live",
        detail="Required for Live multi-worker deployments; Test may operate without Redis.",
    )

    if environment == "live":
        add_check("live_release", "Exact Live profile explicitly approved for production", bool(live_release.get("approved")))
        add_check("live_test_fresh", "Live connection test is fresh", bool(live_release.get("connection_test_fresh")), detail=f'Max age {live_release.get("connection_test_max_age_hours", 24)} hours')
    else:
        add_check("test_mode", "Operating in Test mode", True, blocking=False)

    blocking = [item for item in checks if item["blocking"]]
    passed = sum(1 for item in blocking if item["passed"])
    score = round((passed / len(blocking)) * 100) if blocking else 100
    ready = all(item["passed"] for item in blocking)

    return {
        "provider": "CDAS",
        "api_contract": "v1.5",
        "environment": environment,
        "score": score,
        "ready": ready,
        "grade": "10/10-ready" if ready and score == 100 else "action-required",
        "checks": checks,
        "request_budget": budget,
        "unresolved_operation_count": unresolved,
        "live_release": live_release,
        "provider_rules": {
            "token_max_age_hours": 8,
            "token_idle_expiry_minutes": 10,
            "daily_requests_per_user": 400,
            "mutations_auto_replayed": False,
        },
        "policy_note": (
            "Readiness means LoanHub controls are satisfied for the selected environment. "
            "It does not itself grant DataNet/CDAS production permission or replace external onboarding/UAT approval."
        ),
    }


@router.get("/request-budget")
def get_cdas_request_budget(
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Return LoanHub's local CDAS quota counter without contacting CDAS."""
    _require_lending_user(context)
    assert context.company_id is not None
    row = get_configuration(db, context.company_id)
    environment = str(row.environment or "test").strip().lower() if row else "test"
    return get_cdas_request_budget_status(db, company_id=context.company_id, environment=environment)



@router.get("/bulk-affordability/preview")
def preview_bulk_affordability(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Management-only planning; no external provider call or assessment."""
    _require_company_manager(context)
    environment = _company_cdas_environment(db, context.company_id)
    budget = get_cdas_request_budget_status(db, company_id=context.company_id, environment=environment)
    result = discover_candidates(db, company_id=context.company_id, branch_id=context.branch_id,
                                 page=page, page_size=page_size)
    return {**result, "environment": environment, "budget": budget,
            "estimated_capacity": planned_capacity(int(budget["remaining"]), result["unique_candidates"]),
            "requests_per_report": REQUESTS_PER_FULL_REPORT, "request_reserve": REQUEST_RESERVE,
            "execution_enabled": False}


class BulkDraftRequest(BaseModel):
    account_ids: list[UUID] = Field(default_factory=list, max_length=500)
    all_eligible: bool = False


def _draft_payload(row: CdasBulkDraft, include_items: bool = False):
    result = {"id": str(row.id), "created_at": row.created_at,
              "environment": row.environment, "count": len(row.items),
              "status": "requires_consent_review", "execution_enabled": False}
    if include_items:
        result["items"] = row.items
    return result


def _draft_query(db, context):
    query = db.query(CdasBulkDraft).filter(CdasBulkDraft.company_id == context.company_id)
    if context.branch_id is not None:
        query = query.filter(CdasBulkDraft.branch_id == context.branch_id)
    return query


@router.post("/bulk-affordability/drafts", status_code=201)
def create_bulk_draft(payload: BulkDraftRequest, context: TenantContext = Depends(get_tenant_context),
                      db: Session = Depends(get_db)):
    _require_company_manager(context)
    if payload.all_eligible == bool(payload.account_ids):
        raise HTTPException(422, "Select account IDs or all eligible clients, not both")
    ids = set(payload.account_ids)
    if len(ids) != len(payload.account_ids):
        raise HTTPException(422, "Duplicate account IDs")
    result = discover_candidates(db, company_id=context.company_id, branch_id=context.branch_id,
                                 page=1, page_size=501, account_ids=None if payload.all_eligible else ids,
                                 unique_only=True)
    items = result["items"]
    if not items or len(items) > 500 or result["total"] > 500:
        raise HTTPException(422, "A draft must contain 1–500 eligible accounts; select a smaller group")
    if not payload.all_eligible and {str(i) for i in ids} != {i["account_id"] for i in items}:
        raise HTTPException(409, "Selection contains unavailable or duplicate payroll accounts; refresh preview")
    row = CdasBulkDraft(company_id=context.company_id, branch_id=context.branch_id,
                        actor_user_id=context.user.id, environment=_company_cdas_environment(db, context.company_id),
                        items=items)
    db.add(row)
    db.flush()
    db.refresh(row)
    result = _draft_payload(row, True)
    db.commit()
    return result


@router.get("/bulk-affordability/drafts")
def list_bulk_drafts(page: int = Query(1, ge=1), context: TenantContext = Depends(get_tenant_context),
                     db: Session = Depends(get_db)):
    _require_company_manager(context)
    rows = _draft_query(db, context).order_by(CdasBulkDraft.created_at.desc(), CdasBulkDraft.id).offset((page-1)*25).limit(25).all()
    return {"items": [_draft_payload(row) for row in rows]}


@router.get("/bulk-affordability/drafts/{draft_id}")
def get_bulk_draft(draft_id: UUID, context: TenantContext = Depends(get_tenant_context),
                  db: Session = Depends(get_db)):
    _require_company_manager(context)
    row = _draft_query(db, context).filter(CdasBulkDraft.id == draft_id).first()
    if row is None:
        raise HTTPException(404, "Draft not found")
    return _draft_payload(row, True)



class BulkConsentSubmission(BaseModel):
    managed_file_id: UUID
    expires_at: datetime
    borrower_authorization_confirmed: Literal[True]


class BulkRecordedAuthorization(BaseModel):
    account_ids: list[UUID] = Field(min_length=1, max_length=500)
    method: Literal["verbal", "written"]
    borrower_authorization_confirmed: Literal[True]
    expires_at: datetime


@router.post("/bulk-affordability/drafts/{draft_id}/recorded-authorization", status_code=201)
def record_bulk_authorization(draft_id: UUID, payload: BulkRecordedAuthorization,
                              context: TenantContext = Depends(get_tenant_context),
                              db: Session = Depends(get_db)):
    """Capture actual authorization; this does not approve or unlock live CDAS."""
    _require_company_manager(context)
    now = datetime.now(timezone.utc)
    if payload.expires_at.tzinfo is None or not now < payload.expires_at <= now + timedelta(days=365):
        raise HTTPException(422, "Consent expiry must be timezone-aware and within one year")
    ids = sorted(set(payload.account_ids), key=str)
    if len(ids) != len(payload.account_ids):
        raise HTTPException(422, "Duplicate accounts")
    rows = []
    for account_id in ids:
        draft, account, item = _consent_scope(db, context, draft_id, account_id)
        if _consent_events(db, context, draft_id, account_id).first() is not None:
            raise HTTPException(409, "Existing authorization history must be reviewed individually")
        rows.append(CdasBulkConsent(company_id=context.company_id, branch_id=draft.branch_id,
            draft_id=draft.id, account_id=account.id, actor_user_id=context.user.id,
            evidence={"status": "recorded_pending_policy", "purpose": PURPOSE,
                      "borrower_id": str(account.borrower_id), "employee_number": item["employee_number"],
                      "method": payload.method, "expires_at": payload.expires_at.isoformat(),
                      "borrower_authorization_confirmed": True}))
    db.add_all(rows)
    db.commit()
    return {"recorded": len(rows), "execution_enabled": False}


class BulkConsentDecision(BaseModel):
    submission_id: UUID
    decision: Literal["approved", "rejected"]
    reason: str = Field(min_length=3, max_length=500)


def _consent_scope(db, context, draft_id, account_id):
    # Serialize submissions and review decisions per draft, including concurrent requests.
    draft = _draft_query(db, context).filter(CdasBulkDraft.id == draft_id).first()
    if draft is None or not any(item["account_id"] == str(account_id) for item in draft.items):
        raise HTTPException(404, "Draft client not found")
    db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
               {"key": f"cdas-consent:{draft_id}:{account_id}"})
    account = db.query(CompanyBorrowerAccount).filter(
        CompanyBorrowerAccount.id == account_id,
        CompanyBorrowerAccount.company_id == context.company_id,
    ).first()
    if account is None or (draft.branch_id is not None and account.branch_id != draft.branch_id):
        raise HTTPException(404, "Draft client not found")
    live = discover_candidates(db, company_id=context.company_id, branch_id=context.branch_id,
                               page=1, page_size=1, account_ids={account_id}, unique_only=True)
    item = next(i for i in draft.items if i["account_id"] == str(account_id))
    if not live["items"] or live["items"][0]["employee_number"] != item["employee_number"]:
        raise HTTPException(409, "Payroll identity changed; create a new draft")
    return draft, account, item


def _consent_events(db, context, draft_id, account_id):
    return db.query(CdasBulkConsent).filter(
        CdasBulkConsent.company_id == context.company_id,
        CdasBulkConsent.draft_id == draft_id,
        CdasBulkConsent.account_id == account_id,
    )


def _consent_payload(row):
    return {"id": str(row.id), "actor_user_id": str(row.actor_user_id),
            "created_at": row.created_at, "evidence": row.evidence}


def _consent_file_digest(db, account, file_id, expected=None):
    file = db.query(ManagedFile).filter(ManagedFile.id == file_id,
                                       ManagedFile.company_id == account.company_id).first()
    if file is None or file.branch_id != account.branch_id:
        raise HTTPException(404, "Consent file not found")
    return verify_managed_cdas_consent_bytes(file=file, company_id=account.company_id,
                                            borrower_id=account.borrower_id, expected_digest=expected)


@router.get("/bulk-affordability/drafts/{draft_id}/clients/{account_id}/consent/files")
def list_bulk_consent_files(draft_id: UUID, account_id: UUID,
                            context: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    _require_company_manager(context)
    _, account, _ = _consent_scope(db, context, draft_id, account_id)
    files = db.query(ManagedFile).filter(
        ManagedFile.company_id == account.company_id,
        ManagedFile.branch_id.is_not_distinct_from(account.branch_id),
        ManagedFile.linked_entity_type == "borrower_evaluation",
        ManagedFile.linked_entity_id == str(account.borrower_id),
        ManagedFile.is_deleted.is_(False), ManagedFile.scan_status == "clean",
        ManagedFile.quarantined_reason.is_(None),
        ManagedFile.mime_type.in_(["application/pdf", "image/png", "image/jpeg"]),
    ).order_by(ManagedFile.created_at.desc()).limit(100).all()
    return {"items": [{"id": str(f.id), "name": f.original_name} for f in files]}


@router.post("/bulk-affordability/drafts/{draft_id}/clients/{account_id}/consent", status_code=201)
def submit_bulk_consent(draft_id: UUID, account_id: UUID, payload: BulkConsentSubmission,
                        context: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    _require_company_manager(context)
    draft, account, item = _consent_scope(db, context, draft_id, account_id)
    now = datetime.now(timezone.utc)
    if payload.expires_at.tzinfo is None or not now < payload.expires_at <= now + timedelta(days=365):
        raise HTTPException(422, "Consent expiry must be timezone-aware and within one year")
    digest = _consent_file_digest(db, account, payload.managed_file_id)
    row = CdasBulkConsent(company_id=context.company_id, branch_id=draft.branch_id,
                          draft_id=draft.id, account_id=account.id, actor_user_id=context.user.id,
                          evidence={"status": "pending", "purpose": PURPOSE,
                                    "borrower_id": str(account.borrower_id),
                                    "employee_number": item["employee_number"],
                                    "managed_file_id": str(payload.managed_file_id),
                                    "document_sha256": digest, "expires_at": payload.expires_at.isoformat(),
                                    "borrower_authorization_confirmed": True})
    db.add(row)
    db.flush()
    db.refresh(row)
    result = _consent_payload(row)
    db.commit()
    return result


@router.post("/bulk-affordability/drafts/{draft_id}/clients/{account_id}/consent/review", status_code=201)
def review_bulk_consent(draft_id: UUID, account_id: UUID, payload: BulkConsentDecision,
                        context: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    _require_company_manager(context)
    draft, account, item = _consent_scope(db, context, draft_id, account_id)
    latest = _consent_events(db, context, draft_id, account_id).order_by(
        CdasBulkConsent.created_at.desc(), CdasBulkConsent.id.desc()).first()
    if latest is None or latest.id != payload.submission_id or latest.evidence.get("status") != "pending":
        raise HTTPException(409, "Only the latest pending submission can be reviewed")
    if latest.actor_user_id == context.user.id:
        raise HTTPException(403, "An independent reviewer is required")
    evidence = dict(latest.evidence)
    now = datetime.now(timezone.utc)
    if payload.decision == "approved":
        if datetime.fromisoformat(evidence["expires_at"]) <= now:
            raise HTTPException(409, "Consent expired")
        _consent_file_digest(db, account, UUID(evidence["managed_file_id"]), evidence["document_sha256"])
    reason = payload.reason.strip()
    if len(reason) < 3:
        raise HTTPException(422, "A review reason is required")
    evidence.update(status=payload.decision, reason=reason, submission_id=str(latest.id),
                    submitted_by_user_id=str(latest.actor_user_id), verified_at=now.isoformat(),
                    verified_by_user_id=str(context.user.id))
    row = CdasBulkConsent(company_id=context.company_id, branch_id=draft.branch_id,
                          draft_id=draft.id, account_id=account.id, actor_user_id=context.user.id,
                          evidence=evidence)
    db.add(row)
    db.flush()
    db.refresh(row)
    result = _consent_payload(row)
    db.commit()
    return result


@router.get("/bulk-affordability/drafts/{draft_id}/clients/{account_id}/consent")
def list_bulk_consent(draft_id: UUID, account_id: UUID, page: int = Query(1, ge=1),
                      context: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    _require_company_manager(context)
    draft = _draft_query(db, context).filter(CdasBulkDraft.id == draft_id).first()
    if draft is None or not any(item["account_id"] == str(account_id) for item in draft.items):
        raise HTTPException(404, "Draft client not found")
    rows = _consent_events(db, context, draft_id, account_id).order_by(
        CdasBulkConsent.created_at.desc(), CdasBulkConsent.id.desc()).offset((page-1)*25).limit(25).all()
    return {"items": [_consent_payload(row) for row in rows], "execution_enabled": False}




class BulkExecuteRequest(BaseModel):
    confirmed: Literal[True]
    environment: Literal["test", "live"] = "test"


def _bulk_execution_enabled(company_id, environment):
    return environment == "test" or (environment == "live" and str(company_id) in {
        value.strip().lower() for value in settings.CDAS_BULK_LIVE_COMPANY_IDS.split(",")
    })


def _approved_bulk_consent(db, context, draft, account, item):
    row = _consent_events(db, context, draft.id, account.id).order_by(
        CdasBulkConsent.created_at.desc(), CdasBulkConsent.id.desc()).first()
    if row is None:
        raise HTTPException(409, "Approved consent required")
    e = row.evidence
    try:
        evidence = SimpleNamespace(
            company_id=row.company_id, borrower_id=UUID(e["borrower_id"]),
            employee_number=e["employee_number"], reference=str(row.id), purpose=e["purpose"],
            status=e["status"], document_id=UUID(e["managed_file_id"]),
            document_sha256=e["document_sha256"], verified_at=datetime.fromisoformat(e["verified_at"]),
            expires_at=datetime.fromisoformat(e["expires_at"]),
            submitted_by_user_id=UUID(e["submitted_by_user_id"]),
            verified_by_user_id=UUID(e["verified_by_user_id"]),
            borrower_authorization_confirmed=e["borrower_authorization_confirmed"] is True,
        )
    except (KeyError, ValueError, TypeError):
        raise HTTPException(409, "Consent is missing required approval evidence")
    blockers = consent_evidence_blockers(evidence=evidence, company_id=context.company_id,
        borrower_id=account.borrower_id, employee_number=item["employee_number"],
        reference=str(row.id), operator_user_id=context.user.id)
    if blockers:
        raise HTTPException(409, {"message": "Consent is not valid for execution", "blockers": blockers})
    _consent_file_digest(db, account, evidence.document_id, evidence.document_sha256)
    return row


@router.post("/bulk-affordability/drafts/{draft_id}/clients/{account_id}/execute")
async def execute_bulk_client(draft_id: UUID, account_id: UUID, payload: BulkExecuteRequest,
                              context: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    """One explicit request per client; durable reservation prevents unsafe replay."""
    _require_company_manager(context)
    draft, account, item = _consent_scope(db, context, draft_id, account_id)
    existing = db.query(CdasBulkResult).filter(CdasBulkResult.draft_id == draft.id,
        CdasBulkResult.account_id == account.id, CdasBulkResult.company_id == context.company_id).first()
    if existing:
        return {"status": existing.status, "outcome": existing.outcome, "replayed": True}
    consent = _approved_bulk_consent(db, context, draft, account, item)
    environment = draft.environment
    if _company_cdas_environment(db, context.company_id) != environment:
        raise HTTPException(409, "CDAS environment changed; create a new draft")
    if payload.environment != environment:
        raise HTTPException(409, "Confirm the current CDAS environment")
    if not _bulk_execution_enabled(context.company_id, environment):
        raise HTTPException(409, "Live bulk execution is not enabled for this company")
    budget = get_cdas_request_budget_status(db, company_id=context.company_id, environment=environment)
    if planned_capacity(int(budget["remaining"]), 1) < 1:
        raise HTTPException(409, "Insufficient remaining CDAS request capacity")
    consent_id = consent.id
    row = CdasBulkResult(company_id=context.company_id, branch_id=draft.branch_id,
        draft_id=draft.id, account_id=account.id, actor_user_id=context.user.id,
        consent_id=consent_id, status="reserved", outcome={})
    db.add(row)
    db.flush()
    result_id = row.id
    db.commit()
    def recheck():
        current_draft, current_account, current_item = _consent_scope(db, context, draft_id, account_id)
        current = _approved_bulk_consent(db, context, current_draft, current_account, current_item)
        if (current.id != consent_id or _company_cdas_environment(db, context.company_id) != environment
                or not _bulk_execution_enabled(context.company_id, environment)):
            raise HTTPException(409, "Consent or environment changed during assessment")
    def finish(outcome):
        row = db.query(CdasBulkResult).filter(CdasBulkResult.id == result_id,
            CdasBulkResult.company_id == context.company_id).one()
        row.status = "completed"
        row.outcome = outcome
    try:
        recheck()
        outcome = await _issue_client_cdas_affordability_report(account_id, context, db,
            _bulk_recheck=recheck, _expected_environment=environment,
            _expected_employee_number=item["employee_number"], _bulk_finish=finish)
        return {"status": "completed", "outcome": outcome, "replayed": False}
    except Exception:
        db.rollback()
        outcome = {"message": "Assessment interrupted; provider or document outcome requires review"}
        status = "uncertain"
    row = db.query(CdasBulkResult).filter(CdasBulkResult.id == result_id,
        CdasBulkResult.company_id == context.company_id).one()
    if row.status != "reserved":
        return {"status": row.status, "outcome": row.outcome, "replayed": True}
    row.status = status
    row.outcome = outcome
    db.commit()
    return {"status": status, "outcome": outcome, "replayed": False}


def _bulk_result_snapshot(db, context, draft):
    rows = db.query(CdasBulkResult).filter(
        CdasBulkResult.company_id == context.company_id,
        CdasBulkResult.draft_id == draft.id,
        CdasBulkResult.branch_id.is_not_distinct_from(draft.branch_id),
    ).all()
    by_account = {str(r.account_id): r for r in rows}
    items = []
    for item in draft.items:
        row = by_account.get(item["account_id"])
        result = {"account_id": item["account_id"], "account_reference": item["account_reference"],
                  "employee_number": item["employee_number"], "status": row.status if row else "pending"}
        if row and row.status == "completed":
            result.update({key: row.outcome.get(key) for key in
                           ("affordability", "reference", "file_id", "assessed_at", "deduction_count")})
        items.append(result)
    return items


@router.get("/bulk-affordability/drafts/{draft_id}/results")
def list_bulk_results(draft_id: UUID, context: TenantContext = Depends(get_tenant_context),
                      db: Session = Depends(get_db)):
    _require_company_manager(context)
    draft = _draft_query(db, context).filter(CdasBulkDraft.id == draft_id).first()
    if draft is None:
        raise HTTPException(404, "Draft not found")
    items = _bulk_result_snapshot(db, context, draft)
    return {"draft_id": str(draft.id), "environment": draft.environment, "items": items,
            "execution_enabled": _bulk_execution_enabled(context.company_id, draft.environment),
            "completed": sum(item["status"] == "completed" for item in items)}


@router.get("/bulk-affordability/drafts/{draft_id}/summary.pdf")
def download_bulk_summary(draft_id: UUID, context: TenantContext = Depends(get_tenant_context),
                          db: Session = Depends(get_db)):
    _require_company_manager(context)
    draft = _draft_query(db, context).filter(CdasBulkDraft.id == draft_id).first()
    if draft is None:
        raise HTTPException(404, "Draft not found")
    items = _bulk_result_snapshot(db, context, draft)
    content = build_bulk_summary_pdf(draft_reference=str(draft.id), environment=draft.environment,
                                     generated_at=datetime.now(timezone.utc), items=items)
    return Response(content=content, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="CDAS-bulk-{draft.id}.pdf"',
                             "Cache-Control": "no-store"})


def _loan_registration_context(
    db: Session,
    *,
    company_id: UUID,
    loan_id: UUID,
) -> tuple[ClientCompanyLoan, CDASPayrollProfile | None, dict[str, Any] | None, list[str], str]:
    loan = (
        db.query(ClientCompanyLoan)
        .filter(
            ClientCompanyLoan.id == loan_id,
            ClientCompanyLoan.company_id == company_id,
        )
        .first()
    )
    if not loan:
        raise HTTPException(status_code=404, detail="Loan not found")

    reasons: list[str] = []
    if not loan.cdas_collection_enabled:
        reasons.append("CDAS collection is not enabled for this loan")
    if loan.status not in {LoanStatus.APPROVED, LoanStatus.ACTIVE}:
        reasons.append("The loan must be approved or active before CDAS registration")

    profile = (
        db.query(CDASPayrollProfile)
        .filter(
            CDASPayrollProfile.company_id == company_id,
            CDASPayrollProfile.borrower_id == loan.borrower_id,
        )
        .first()
    )
    if not profile or not str(profile.employee_number or "").strip():
        reasons.append("A CDAS payroll profile with an employee number is required")
    elif not profile.verified:
        reasons.append("The borrower CDAS payroll profile has not been verified")

    try:
        item_code = get_company_item_code(db, company_id)
    except Exception:
        item_code = ""
    if not item_code:
        reasons.append("Configure the company's CDAS Item Code before registration")

    plan = dict(loan.cdas_collection_plan or {})
    effective_month = str(plan.get("effective_month") or "").strip()
    if not effective_month and loan.first_payment_due:
        effective_month = loan.first_payment_due.strftime("%Y-%m")
    if not effective_month:
        reasons.append("The loan does not have a CDAS effective month")

    provider_payload = None
    if not reasons and profile:
        provider_payload = CdasLifecyclePayload(
            request_type=1,
            deduction_id=0,
            employee_no=profile.employee_number,
            loan_policy=1,
            item_code=item_code,
            deduction_amount=loan.installment_amount or 0,
            total_installment=int(loan.repayment_period or 0),
            principal_amount=loan.balance or 0,
            effective_month=effective_month,
            reference_no=loan.loan_reference,
        ).provider_payload()

    return loan, profile, provider_payload, reasons, effective_month


def _matching_cdas_loan_for_employee(
    db: Session,
    *,
    company_id: UUID,
    employee_no: str,
) -> tuple[CDASPayrollProfile | None, ClientCompanyLoan | None]:
    normalized = employee_no.strip()
    profile = (
        db.query(CDASPayrollProfile)
        .filter(
            CDASPayrollProfile.company_id == company_id,
            CDASPayrollProfile.employee_number == normalized,
            CDASPayrollProfile.verified.is_(True),
        )
        .first()
    )
    if not profile:
        return None, None

    loan = (
        db.query(ClientCompanyLoan)
        .filter(
            ClientCompanyLoan.company_id == company_id,
            ClientCompanyLoan.borrower_id == profile.borrower_id,
            ClientCompanyLoan.cdas_collection_enabled.is_(True),
            ClientCompanyLoan.status.in_([LoanStatus.APPROVED, LoanStatus.ACTIVE]),
        )
        .order_by(ClientCompanyLoan.approved_at.desc().nullslast(), ClientCompanyLoan.id.desc())
        .first()
    )
    return profile, loan


def _auto_deduction_period(*, principal_amount: Decimal, deduction_amount: Decimal) -> int:
    if principal_amount <= 0:
        raise HTTPException(status_code=409, detail="No outstanding loan balance remains to deduct")
    if deduction_amount <= 0 or deduction_amount.as_tuple().exponent < -2:
        raise HTTPException(status_code=422, detail="Deduction amount must be positive and rounded to cents")
    period = int((principal_amount / deduction_amount).to_integral_value(rounding=ROUND_CEILING))
    if period < 1:
        period = 1
    if period > 600:
        raise HTTPException(
            status_code=409,
            detail="The calculated deduction period exceeds the CDAS maximum of 600 months",
        )
    return period


def _partial_cdas_initial_period(*, amount_owing: Decimal, deduction_amount: Decimal) -> int:
    """Schedule the affordable initial deduction without promising full repayment.

    Never send more than 600 periods and never schedule collections greater
    than the verified amount owed. Future changes/renewal require provider
    approval and a separate borrower authorization for dynamic increases.
    """
    balance = amount_owing.quantize(Decimal("0.01"))
    monthly = deduction_amount.quantize(Decimal("0.01"))
    if balance <= 0 or monthly <= 0 or deduction_amount != monthly:
        raise HTTPException(status_code=422, detail="Amount owing and monthly deduction must be positive cent values")
    periods = min(600, int((balance / monthly).to_integral_value(rounding=ROUND_FLOOR)))
    if periods < 1:
        raise HTTPException(status_code=409, detail="The deduction amount cannot exceed the amount owing")
    return periods


def _exact_cdas_repayment_period(*, amount_owing: Decimal, deduction_amount: Decimal) -> int:
    """Prevent provider schedules of equal deductions from overcollecting debt."""
    total = amount_owing.quantize(Decimal("0.01"))
    payment = deduction_amount.quantize(Decimal("0.01"))
    period = _auto_deduction_period(principal_amount=total, deduction_amount=payment)
    if payment * period != total:
        raise HTTPException(
            status_code=409,
            detail="Equal monthly CDAS deductions do not exactly settle the amount owing. "
                   "Choose a deduction amount that divides the balance in cents exactly; "
                   "a different final deduction requires a separately supported CDAS change process.",
        )
    return period


def _first_provider_int(payload: Any, *keys: str) -> int | None:
    if not isinstance(payload, dict):
        return None
    for key in keys:
        value = payload.get(key)
        if value not in (None, "", 0, "0"):
            try:
                return int(value)
            except (TypeError, ValueError):
                return None
    return None






@router.post("/history/import/preview")
async def preview_historical_cdas_csv(
    file: UploadFile = File(...),
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Review a historical portal CSV without committing or changing any loan."""
    _require_company_manager(context)
    if not (file.filename or "").lower().endswith((".csv", ".xlsx")):
        raise HTTPException(status_code=422, detail="Upload a CDAS CSV or Excel (.xlsx) export")
    raw = await file.read(2_000_001)
    try:
        preview = preview_cdas_history_file(raw, file.filename or "")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Only scoped LoanHub mandates are used. Unknown external provider records
    # remain unmatched until a separately authorized historical-import process.
    mandate_query = db.query(CDASDeductionMandate).filter(
        CDASDeductionMandate.company_id == context.company_id,
    )
    if context.branch_id is not None:
        mandate_query = mandate_query.filter(CDASDeductionMandate.branch_id == context.branch_id)
    mandates = mandate_query.all()
    candidates = [
        {
            "id": str(m.id),
            "employee_no": m.employee_number,
            "mandate_number": m.mandate_number,
            "external_reference": m.external_reference,
            "monthly_amount": str(m.monthly_deduction),
        }
        for m in mandates
    ]
    reconciliation = reconcile_preview_rows(preview["rows"], candidates)
    fingerprint = hashlib.sha256(raw).hexdigest()
    # Audit the review without storing the uploaded file, identity details,
    # or historical financial rows. Repeated previews remain read-only.
    db.add(AuditLog(
        user_id=context.user.id,
        company_id=context.company_id,
        branch_id=context.branch_id,
        action="cdas.historical_import_previewed",
        table_name="audit_logs",
        entity_type="cdas_history_import_preview",
        description="Historical CDAS CSV assessed for future reconciliation (read-only).",
        actor_role=context.role.value,
        status="success",
        event_data={
            "source_sha256": fingerprint,
            "valid_count": preview["valid_count"],
            "invalid_count": preview["invalid_count"],
            "duplicate_count": preview["duplicate_count"],
            "reconciliation_counts": reconciliation["counts"],
            "persisted": False,
        },
    ))
    db.commit()
    return {**preview, "source_sha256": fingerprint, "reconciliation": reconciliation}


@router.post("/history/import/stage")
async def stage_historical_cdas_csv(
    file: UploadFile = File(...),
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Stage pre-integration CDAS rows for review; never post payments."""
    _require_company_manager(context)
    if not (file.filename or "").lower().endswith((".csv", ".xlsx")):
        raise HTTPException(status_code=422, detail="Expected CDAS CSV or Excel (.xlsx) export")
    raw = await file.read(2_000_001)
    try:
        preview = preview_cdas_history_file(raw, file.filename or "")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if preview["invalid_count"] or not preview["valid_count"]:
        raise HTTPException(status_code=422, detail="Fix invalid rows before staging a non-empty export")
    fingerprint = hashlib.sha256(raw).hexdigest()
    existing = db.query(CdasHistoricalImportBatch).filter(
        CdasHistoricalImportBatch.company_id == context.company_id,
        CdasHistoricalImportBatch.source_sha256 == fingerprint,
    )
    if context.branch_id is None:
        existing = existing.filter(CdasHistoricalImportBatch.branch_id.is_(None))
    else:
        existing = existing.filter(CdasHistoricalImportBatch.branch_id == context.branch_id)
    if existing.first():
        raise HTTPException(status_code=409, detail="This historical CSV was already staged for this scope")
    batch = CdasHistoricalImportBatch(
        company_id=context.company_id, branch_id=context.branch_id,
        source_sha256=fingerprint, source_filename=(file.filename or "cdas-history.csv")[:255],
        status="staged", row_count=preview["valid_count"],
        invalid_count=preview["invalid_count"], duplicate_count=preview["duplicate_count"],
        imported_by_user_id=context.user.id,
    )
    db.add(batch)
    db.flush()
    for line_number, record in enumerate(preview["rows"], start=1):
        db.add(CdasHistoricalImportRow(
            batch_id=batch.id, company_id=context.company_id, branch_id=context.branch_id,
            line_number=line_number, employee_no=record["employee_no"],
            employee_name=record["employee_name"], policy_reference=record["policy_reference"],
            monthly_amount=Decimal(record["monthly_amount"].replace(",", "")),
            principal_amount=Decimal(record["principal_amount"].replace(",", "")),
            total_installments=int(record["total_installment"]),
            starting_month=record["starting_month"], ending_month=record["ending_month"],
            reconciliation_status="pending", source_record=record,
        ))
    db.add(AuditLog(
        user_id=context.user.id, company_id=context.company_id, branch_id=context.branch_id,
        action="cdas.historical_import_staged", entity_type="cdas_historical_import",
        record_id=batch.id, description="Read-only historical records staged for review",
        status="success", event_data={
            "source_sha256": fingerprint, "rows": preview["valid_count"],
            "duplicates_in_file": preview["duplicate_count"],
            "financial_postings": 0,
        },
    ))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Historical CSV already staged or import conflicted; review existing batches") from exc
    return {"batch_id": str(batch.id), "status": "staged", "rows": preview["valid_count"],
            "source_sha256": fingerprint, "financial_postings": 0}


@router.get("/history/import/batches")
def list_historical_cdas_batches(
    limit: int = Query(50, ge=1, le=100),
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """List isolated historical files for a company's authorized managers."""
    _require_company_manager(context)
    query = db.query(CdasHistoricalImportBatch).filter(
        CdasHistoricalImportBatch.company_id == context.company_id,
    )
    if context.branch_id is not None:
        query = query.filter(CdasHistoricalImportBatch.branch_id == context.branch_id)
    batches = query.order_by(CdasHistoricalImportBatch.created_at.desc()).limit(limit).all()
    return {"items": [
        {"id": str(batch.id), "source_filename": batch.source_filename,
         "source_sha256": batch.source_sha256, "status": batch.status,
         "row_count": batch.row_count, "invalid_count": batch.invalid_count,
         "duplicate_count": batch.duplicate_count, "created_at": batch.created_at}
        for batch in batches
    ]}


@router.get("/history/import/batches/{batch_id}/rows")
def list_historical_cdas_batch_rows(
    batch_id: UUID,
    limit: int = Query(100, ge=1, le=250),
    page: int = Query(1, ge=1),
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Read historical staging records; never initiate a CDAS transaction."""
    _require_company_manager(context)
    batch_query = db.query(CdasHistoricalImportBatch).filter(
        CdasHistoricalImportBatch.company_id == context.company_id,
        CdasHistoricalImportBatch.id == batch_id,
    )
    if context.branch_id is not None:
        batch_query = batch_query.filter(CdasHistoricalImportBatch.branch_id == context.branch_id)
    batch = batch_query.first()
    if batch is None:
        raise HTTPException(status_code=404, detail="Historical import batch not found")
    query = db.query(CdasHistoricalImportRow).filter(
        CdasHistoricalImportRow.company_id == context.company_id,
        CdasHistoricalImportRow.batch_id == batch.id,
    )
    if context.branch_id is not None:
        query = query.filter(CdasHistoricalImportRow.branch_id == context.branch_id)
    total = query.count()
    rows = query.order_by(CdasHistoricalImportRow.line_number).offset((page - 1) * limit).limit(limit).all()
    return {
        "batch_id": str(batch.id), "status": batch.status,
        "total": total, "page": page, "page_size": limit,
        "items": [{
            "id": str(row.id), "line_number": row.line_number,
            "employee_no": row.employee_no, "employee_name": row.employee_name,
            "policy_reference": row.policy_reference,
            "monthly_amount": str(row.monthly_amount),
            "principal_amount": str(row.principal_amount),
            "total_installments": row.total_installments,
            "starting_month": row.starting_month, "ending_month": row.ending_month,
            "reconciliation_status": row.reconciliation_status,
            "matched_mandate_id": str(row.matched_mandate_id) if row.matched_mandate_id else None,
        } for row in rows],
    }


class CdasHistoricalReviewDecision(BaseModel):
    decision: Literal["approved", "rejected"]
    reason: str = Field(min_length=10, max_length=1000)


@router.post("/history/import/batches/{batch_id}/rows/{row_id}/review")
def review_historical_cdas_row(
    batch_id: UUID,
    row_id: UUID,
    request: CdasHistoricalReviewDecision,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Approve historical evidence for reporting only; never post a payment."""
    _require_company_manager(context)
    batch_query = db.query(CdasHistoricalImportBatch).filter(
        CdasHistoricalImportBatch.id == batch_id,
        CdasHistoricalImportBatch.company_id == context.company_id,
    )
    if context.branch_id is not None:
        batch_query = batch_query.filter(CdasHistoricalImportBatch.branch_id == context.branch_id)
    batch = batch_query.first()
    if batch is None:
        raise HTTPException(status_code=404, detail="Historical import batch not found")
    row_query = db.query(CdasHistoricalImportRow).filter(
        CdasHistoricalImportRow.id == row_id,
        CdasHistoricalImportRow.batch_id == batch.id,
        CdasHistoricalImportRow.company_id == context.company_id,
    )
    if context.branch_id is not None:
        row_query = row_query.filter(CdasHistoricalImportRow.branch_id == context.branch_id)
    row = row_query.with_for_update().first()
    if row is None:
        raise HTTPException(status_code=404, detail="Historical import row not found")
    if row.reconciliation_status != "pending":
        raise HTTPException(status_code=409, detail="Historical record has already been reviewed")
    row.reconciliation_status = request.decision
    db.add(AuditLog(
        company_id=context.company_id, branch_id=context.branch_id,
        user_id=context.user.id, action="cdas.historical_row_reviewed",
        entity_type="cdas_historical_import_row", record_id=row.id,
        description="Historical CDAS evidence reviewed for reporting only",
        before_data={"reconciliation_status": "pending"},
        after_data={"reconciliation_status": request.decision},
        event_data={"batch_id": str(batch.id), "reason": request.reason,
                    "financial_postings": 0},
        status="success",
    ))
    db.commit()
    return {"row_id": str(row.id), "batch_id": str(batch.id),
            "reconciliation_status": row.reconciliation_status,
            "financial_postings": 0}


@router.get("/history/transactions")
def get_cdas_transaction_log(
    limit: int = Query(100, ge=1, le=500),
    page: int = Query(1, ge=1),
    search: str = Query("", max_length=200),
    state: str = Query("", max_length=80),
    operation_type: str = Query("", max_length=100),
    actor_user_id: UUID | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    sort_order: Literal["asc", "desc"] = "desc",
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """LoanHub-side equivalent of the original CDAS portal transaction log.

    The provider API does not expose a transaction-log endpoint. LoanHub uses
    its durable provider-operation ledger plus PAYG transaction ledger instead
    of fabricating an undocumented CDAS call.
    """
    _require_lending_user(context)
    assert context.company_id is not None
    environment = _company_cdas_environment(db, context.company_id)
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=422, detail="date_from must be on or before date_to")

    operation_query = db.query(CdasProviderOperation).filter(
        CdasProviderOperation.company_id == context.company_id,
        CdasProviderOperation.environment == environment,
    )
    if context.branch_id is not None:
        operation_query = operation_query.filter(
            CdasProviderOperation.branch_id == context.branch_id
        )
    operations = (
        operation_query
        .order_by(CdasProviderOperation.created_at.desc())
        .all()
    )

    # PAYG transactions have no branch_id. Showing company-wide metering to a
    # branch-scoped operator would disclose activity outside their branch.
    payg_rows = []
    if context.branch_id is None:
        payg_rows = (
            db.query(PlatformCdasTransaction)
            .filter(
                PlatformCdasTransaction.company_id == context.company_id,
                PlatformCdasTransaction.environment == environment,
            )
            .order_by(PlatformCdasTransaction.accrued_at.desc())
            .all()
        )

    items: list[dict[str, Any]] = []
    for row in operations:
        items.append(
            {
                "source": "provider_operation",
                "id": str(row.id),
                "occurred_at": row.completed_at or row.submitted_at or row.created_at,
                "operation_type": row.operation_type,
                "state": row.state,
                "employee_no": row.employee_no,
                "deduction_id": row.deduction_id,
                "reference_no": row.reference_no,
                "provider_status_code": row.provider_status_code,
                "requires_reconciliation": bool(row.requires_reconciliation),
                "error_message": row.error_message,
                "actor_user_id": str(row.actor_user_id) if row.actor_user_id else None,
                "request_snapshot": row.request_snapshot or {},
                "response_snapshot": row.response_snapshot or {},
            }
        )

    for row in payg_rows:
        metadata = dict(row.metadata_json or {})
        items.append(
            {
                "source": "metered_transaction",
                "id": str(row.id),
                "occurred_at": row.accrued_at,
                "operation_type": row.operation_type,
                "state": row.status,
                "employee_no": metadata.get("employee_number"),
                "deduction_id": metadata.get("deduction_id"),
                "reference_no": row.source_reference,
                "provider_status_code": metadata.get("provider_status_code"),
                "requires_reconciliation": bool(metadata.get("requires_reconciliation")),
                "error_message": None,
                "actor_user_id": str(row.actor_user_id) if row.actor_user_id else None,
                "request_snapshot": {},
                "response_snapshot": metadata,
                "amount": str(row.amount),
                "currency": row.currency,
                "transaction_reference": row.transaction_reference,
            }
        )

    # Enrich only with mandates belonging to this company and accessible branch.
    # Require both employee number and reference: an employee may have multiple
    # historical deductions, so employee-only matches are unsafe.
    mandate_query = db.query(CDASDeductionMandate).filter(
        CDASDeductionMandate.company_id == context.company_id,
    )
    if context.branch_id is not None:
        mandate_query = mandate_query.filter(
            CDASDeductionMandate.branch_id == context.branch_id,
        )
    mandates_by_key: dict[tuple[str, str], list[CDASDeductionMandate]] = {}
    for mandate in mandate_query.all():
        for reference in (mandate.mandate_number, mandate.external_reference):
            if reference and mandate.employee_number:
                key = (str(mandate.employee_number).strip(), str(reference).strip())
                bucket = mandates_by_key.setdefault(key, [])
                if all(m.id != mandate.id for m in bucket):
                    bucket.append(mandate)

    for item in items:
        item.update({
            "monthly_deduction": None, "principal_amount": None,
            "total_installments": None, "starting_month": None,
            "ending_month": None, "policy_reference": item.get("reference_no"),
            "details_source": "not_verified",
            "user_name": None, "log_time": None, "acd": None,
        })
        key = (str(item.get("employee_no") or "").strip(),
               str(item.get("reference_no") or "").strip())
        matches = mandates_by_key.get(key, [])
        if len(matches) == 1:
            mandate = matches[0]
            item.update({
                "monthly_deduction": str(mandate.monthly_deduction),
                "principal_amount": str(mandate.total_expected),
                "total_installments": mandate.expected_installments,
                "starting_month": mandate.start_date.isoformat() if mandate.start_date else None,
                "ending_month": mandate.end_date.isoformat() if mandate.end_date else None,
                "details_source": "loanhub_mandate",
            })
        elif len(matches) > 1:
            item["details_source"] = "ambiguous_match"

    # Historical evidence is visible to management only, never to ordinary
    # lending operators who can access the live provider-operation ledger.
    if context.role not in COMPANY_MANAGEMENT_ROLES:
        historical_query_enabled = False
    else:
        historical_query_enabled = True

    # Approved historical records are reporting evidence, not confirmed payments.
    historical_query = db.query(CdasHistoricalImportRow).filter(
        CdasHistoricalImportRow.company_id == context.company_id,
        CdasHistoricalImportRow.reconciliation_status == "approved",
    )
    if context.branch_id is not None:
        historical_query = historical_query.filter(
            CdasHistoricalImportRow.branch_id == context.branch_id,
        )
    for historical in (historical_query.all() if historical_query_enabled else []):
        items.append({
            "source": "historical_import",
            "id": str(historical.id),
            "occurred_at": historical.created_at,
            "reported_at": None,
            "operation_type": "historical_record",
            "state": "approved_evidence",
            "employee_no": historical.employee_no,
            "employee_name": historical.employee_name,
            "deduction_id": None,
            "reference_no": historical.policy_reference,
            "provider_status_code": None,
            "requires_reconciliation": False,
            "error_message": None,
            "actor_user_id": None,
            "request_snapshot": {},
            "response_snapshot": {},
            "monthly_deduction": str(historical.monthly_amount),
            "user_name": (historical.source_record or {}).get("user_name"),
            "log_time": (historical.source_record or {}).get("log_time"),
            "acd": (historical.source_record or {}).get("acd"),
            "principal_amount": str(historical.principal_amount),
            "total_installments": historical.total_installments,
            "starting_month": historical.starting_month,
            "ending_month": historical.ending_month,
            "policy_reference": historical.policy_reference,
            "details_source": "approved_historical_csv",
            "historical_import_batch_id": str(historical.batch_id),
            "historical_date_unverified": True,
            "history_timestamp_kind": "imported_at",
        })

    def sort_key(item: dict[str, Any]):
        value = item.get("occurred_at")
        return value or datetime.min

    term = search.strip().casefold()
    filtered = []
    for item in items:
        occurred = item.get("occurred_at")
        # Historical imports have no verified transaction date: date-range filters
        # must not mistake import time for the original CDAS operation date.
        if (date_from or date_to) and item.get("historical_date_unverified"):
            continue
        if date_from and (not occurred or occurred.date() < date_from):
            continue
        if date_to and (not occurred or occurred.date() > date_to):
            continue
        if state and item.get("state") != state:
            continue
        if operation_type and item.get("operation_type") != operation_type:
            continue
        if actor_user_id and item.get("actor_user_id") != str(actor_user_id):
            continue
        if term and not any(term in str(item.get(field) or "").casefold() for field in (
            "employee_no", "employee_name", "reference_no", "deduction_id", "operation_type",
            "state", "transaction_reference"
        )):
            continue
        filtered.append(item)
    filtered.sort(key=sort_key, reverse=sort_order == "desc")
    total = len(filtered)
    offset = (page - 1) * limit
    return {
        "environment": environment,
        "items": filtered[offset:offset + limit],
        "count": min(max(total - offset, 0), limit),
        "total": total,
        "page": page,
        "page_size": limit,
    }


def _filtered_history_export(
    *, limit: int, search: str, state: str, operation_type: str,
    actor_user_id: UUID | None, date_from: date | None, date_to: date | None,
    sort_order: Literal["asc", "desc"], context: TenantContext, db: Session,
) -> dict[str, Any]:
    # The endpoint intentionally caps exports; never silently represent an
    # incomplete export as the full requested dataset.
    history = get_cdas_transaction_log(
        limit=limit, page=1, search=search, state=state,
        operation_type=operation_type, actor_user_id=actor_user_id,
        date_from=date_from, date_to=date_to, sort_order=sort_order,
        context=context, db=db,
    )
    if history["total"] > limit:
        raise HTTPException(
            status_code=422,
            detail=f"Export matches {history['total']} rows, above the {limit}-row export cap. Narrow the filters.",
        )
    return history


@router.get("/history/transactions.pdf")
def download_cdas_transaction_history_pdf(
    limit: int = Query(500, ge=1, le=500),
    search: str = Query("", max_length=200),
    state: str = Query("", max_length=80),
    operation_type: str = Query("", max_length=100),
    actor_user_id: UUID | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    sort_order: Literal["asc", "desc"] = "desc",
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Export the same scoped filtered LoanHub ledger, not CDAS portal history."""
    history = _filtered_history_export(
        limit=limit, search=search, state=state, operation_type=operation_type,
        actor_user_id=actor_user_id, date_from=date_from, date_to=date_to,
        sort_order=sort_order, context=context, db=db,
    )
    company = context.company
    if company is None:
        raise HTTPException(status_code=422, detail="A company must be selected")
    payload = build_cdas_history_pdf(
        db=db, company=company, entries=history["items"], environment=history["environment"]
    )
    return Response(
        content=payload, media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="loanhub-cdas-operations-history.pdf"',
                 "Cache-Control": "no-store"},
    )


@router.get("/history/transactions.csv")
def download_cdas_transaction_history_csv(
    limit: int = Query(500, ge=1, le=500),
    search: str = Query("", max_length=200),
    state: str = Query("", max_length=80),
    operation_type: str = Query("", max_length=100),
    actor_user_id: UUID | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    sort_order: Literal["asc", "desc"] = "desc",
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """CSV export with server filters, fixed column order and formula safety."""
    history = _filtered_history_export(
        limit=limit, search=search, state=state, operation_type=operation_type,
        actor_user_id=actor_user_id, date_from=date_from, date_to=date_to,
        sort_order=sort_order, context=context, db=db,
    )
    columns = (
        "occurred_at", "history_timestamp_kind", "source", "operation_type", "employee_no", "employee_name", "user_name", "log_time", "acd", "deduction_id",
        "reference_no", "monthly_deduction", "principal_amount",
        "total_installments", "starting_month", "ending_month",
        "policy_reference", "details_source", "state",
        "provider_status_code", "requires_reconciliation", "historical_date_unverified",
    )
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(columns)
    for item in history["items"]:
        writer.writerow([
            "'" + str(item.get(column)) if str(item.get(column) or "").lstrip().startswith(("=", "+", "-", "@")) else str(item.get(column) if item.get(column) is not None else "")
            for column in columns
        ])
    return Response(
        content="\ufeff" + output.getvalue(), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="loanhub-cdas-operations-history.csv"',
                 "Cache-Control": "no-store"},
    )


@router.get("/history/deductions")
def get_cdas_deduction_history(
    limit: int = Query(100, ge=1, le=500),
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Append-only LoanHub lifecycle history for official CDAS deductions."""
    _require_lending_user(context)
    assert context.company_id is not None

    query = (
        db.query(CdasOfficialMandateEvent, CdasOfficialMandateState, CDASDeductionMandate)
        .join(CdasOfficialMandateState, CdasOfficialMandateState.id == CdasOfficialMandateEvent.state_id)
        .join(CDASDeductionMandate, CDASDeductionMandate.id == CdasOfficialMandateState.mandate_id)
        .filter(
            CdasOfficialMandateEvent.company_id == context.company_id,
            CdasOfficialMandateState.company_id == context.company_id,
            CDASDeductionMandate.company_id == context.company_id,
        )
    )
    if context.branch_id is not None:
        query = query.filter(CDASDeductionMandate.branch_id == context.branch_id)

    rows = (
        query.order_by(CdasOfficialMandateEvent.occurred_at.desc())
        .limit(limit)
        .all()
    )
    return {
        "items": [
            {
                "event_id": str(event.id),
                "occurred_at": event.occurred_at,
                "event_type": event.event_type,
                "request_type": event.request_type,
                "success": bool(event.success),
                "message": event.message,
                "provider_status_code": event.provider_status_code,
                "actor_user_id": str(event.actor_user_id) if event.actor_user_id else None,
                "employee_no": mandate.employee_number,
                "deduction_id": state.deduction_id,
                "reference_no": state.reference_no,
                "lifecycle_status": state.lifecycle_status,
                "mandate_status": mandate.status,
                "request_snapshot": event.request_snapshot or {},
                "response_snapshot": event.response_snapshot or {},
            }
            for event, state, mandate in rows
        ],
        "count": len(rows),
    }


@router.get("/operations-kpis")
def get_cdas_operations_kpis(
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_lending_user(context)
    assert context.company_id is not None
    return build_cdas_operations_kpis(
        db,
        company_id=context.company_id,
        branch_id=context.branch_id,
    )


@router.get("/roster-intelligence")
def get_cdas_roster_intelligence(
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_lending_user(context)
    assert context.company_id is not None
    snapshot = latest_roster_snapshot(db, company_id=context.company_id)
    return {
        "available": snapshot is not None,
        "snapshot": snapshot,
    }


@router.post("/roster-intelligence/refresh")
async def refresh_cdas_roster_intelligence(
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_company_manager(context)
    assert context.company_id is not None
    try:
        return await sync_company_roster(
            db,
            company_id=context.company_id,
            actor_user_id=context.user.id,
        )
    except CdasError as exc:
        raise _cdas_http_error(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/loans/operations")
def list_cdas_operational_loans(
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Return one operational CDAS row per company loan.

    This endpoint is intentionally LoanHub-first: the UI can present Add to CDAS,
    Track, Reconcile, Modify and Settle without making operators understand raw
    provider lifecycle fields.
    """
    _require_lending_user(context)
    assert context.company_id is not None

    loans = (
        db.query(ClientCompanyLoan)
        .filter(
            ClientCompanyLoan.company_id == context.company_id,
            ClientCompanyLoan.cdas_collection_enabled.is_(True),
        )
        .order_by(ClientCompanyLoan.created_at.desc())
        .limit(500)
        .all()
    )
    items = []
    for loan in loans:
        mandate = (
            db.query(CDASDeductionMandate)
            .filter(
                CDASDeductionMandate.company_id == context.company_id,
                CDASDeductionMandate.loan_id == loan.id,
            )
            .first()
        )
        state = None
        if mandate:
            state = (
                db.query(CdasOfficialMandateState)
                .filter(
                    CdasOfficialMandateState.company_id == context.company_id,
                    CdasOfficialMandateState.mandate_id == mandate.id,
                )
                .first()
            )

        person = getattr(getattr(loan.borrower, "user", None), "person", None)
        borrower_name = getattr(person, "full_name", None) or str(loan.borrower_id)
        plan = dict(loan.cdas_collection_plan or {})
        lifecycle_status = state.lifecycle_status if state else "not_registered"
        if state and state.requires_reconciliation:
            next_action = "reconcile"
        elif not mandate or not state or (
            state.deduction_id is None
            and lifecycle_status == "registration_failed"
            and not state.requires_reconciliation
        ):
            next_action = "register"
        elif lifecycle_status in {"registered", "registration_pending"}:
            next_action = "track"
        elif lifecycle_status in {"approved", "active", "changed"}:
            next_action = "manage"
        elif lifecycle_status == "settled":
            next_action = "complete"
        else:
            next_action = "track"

        items.append(
            {
                "loan_id": str(loan.id),
                "loan_reference": loan.loan_reference,
                "borrower_id": str(loan.borrower_id),
                "borrower_name": borrower_name,
                "loan_status": getattr(loan.status, "value", str(loan.status)),
                "balance": str(loan.balance or 0),
            "amount_owing": str(loan.balance or 0),
                "installment_amount": str(loan.installment_amount or 0),
                "repayment_period": int(loan.repayment_period or 0),
                "employee_number": mandate.employee_number if mandate else None,
                "mandate_id": str(mandate.id) if mandate else None,
                "mandate_status": mandate.status if mandate else None,
                "deduction_id": state.deduction_id if state else None,
                "cdas_status": state.cdas_status if state else None,
                "lifecycle_status": lifecycle_status,
                "requires_reconciliation": bool(state.requires_reconciliation) if state else False,
                "next_action": next_action,
                "autopilot_enabled": bool(plan),
                "autopilot_pending": plan.get("autopilot_pending"),
                "autopilot_last_result": plan.get("autopilot_last_result"),
                "autopilot_topup_opportunity": plan.get("autopilot_topup_opportunity"),
                "first_payment_due": loan.first_payment_due.isoformat() if loan.first_payment_due else None,
                "maturity_date": loan.maturity_date.isoformat() if loan.maturity_date else None,
            }
        )
    return {"items": items, "count": len(items)}


@router.get("/loans/{loan_id}/registration-draft")
def get_cdas_loan_registration_draft(
    loan_id: UUID,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Build a local CDAS Registration payload without contacting CDAS."""
    _require_company_manager(context)
    assert context.company_id is not None

    loan, _, provider_payload, reasons, _ = _loan_registration_context(
        db,
        company_id=context.company_id,
        loan_id=loan_id,
    )
    registration = None
    if provider_payload:
        registration = {
            "request_type": int(provider_payload["RequestType"]),
            "deduction_id": int(provider_payload["DeductionID"]),
            "employee_no": provider_payload["EmployeeNo"],
            "loan_policy": int(provider_payload["LoanPolicy"]),
            "item_code": provider_payload["ItemCode"],
            "deduction_amount": str(provider_payload["DeductionAmount"]),
            "total_installment": int(provider_payload["TotalInstallment"]),
            "principal_amount": str(provider_payload["PrincipalAmount"]),
            "effective_month": provider_payload["EffectiveMonth"],
            "reference_no": provider_payload["ReferenceNo"],
        }

    return {
        "loan_id": str(loan.id),
        "loan_reference": loan.loan_reference,
        "amount_owing": str(Decimal(str(loan.balance or 0)).quantize(Decimal("0.01"))),
        "ready": not reasons,
        "reasons": reasons,
        "registration": registration,
        "provider_request_sent": False,
    }


@router.post("/loans/{loan_id}/register")
async def register_cdas_deduction_for_loan(
    loan_id: UUID,
    payload: CdasLoanRegistrationConfirmRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Register a confirmed LoanHub loan with CDAS and persist the provider link."""
    _require_company_manager(context)
    _require_confirmed(payload.confirmed)
    if not payload.borrower_consent:
        raise HTTPException(
            status_code=409,
            detail="Confirm the borrower's payroll-deduction consent before CDAS registration",
        )
    assert context.company_id is not None

    loan, profile, provider_request, reasons, effective_month = _loan_registration_context(
        db,
        company_id=context.company_id,
        loan_id=loan_id,
    )
    if reasons or not profile or not provider_request:
        raise HTTPException(status_code=409, detail=" ".join(reasons) or "Loan is not ready for CDAS registration")

    # The operator supplies only the monthly deduction. Affordability and
    # repayment duration are enforced server-side from live CDAS + LoanHub data.
    client = get_company_cdas_client(db, context.company_id)
    affordability_environment = _prepare_cdas_business_operation(
        db,
        company_id=context.company_id,
        operation_type="affordability",
    )
    try:
        affordability = Decimal(str(await client.check_affordability(profile.employee_number)))
    except CdasError as exc:
        raise _cdas_http_error(exc) from exc
    _record_cdas_business_operation(
        db,
        context=context,
        environment=affordability_environment,
        operation_type="affordability",
        source_reference=profile.employee_number,
    )
    if payload.deduction_amount > affordability:
        raise HTTPException(
            status_code=409,
            detail=f"Deduction amount cannot exceed the employee's CDAS affordability of M {affordability:.2f}",
        )

    principal_amount = Decimal(str(loan.balance or 0)).quantize(Decimal("0.01"))
    if payload.dynamic_top_up_consent:
        if payload.dynamic_top_up_maximum is None or not (
            payload.deduction_amount <= payload.dynamic_top_up_maximum <= principal_amount
        ):
            raise HTTPException(
                status_code=409,
                detail="Automatic monthly increases require an authorised maximum deduction between the current deduction and the outstanding balance",
            )
    # Partial initial deductions are bounded by the provider's 600-period
    # maximum. This is not an automatic mandate renewal.
    deduction_period = _partial_cdas_initial_period(
        amount_owing=principal_amount,
        deduction_amount=payload.deduction_amount,
    )
    partial_collection = payload.deduction_amount * deduction_period < principal_amount

    provider_request = dict(provider_request)
    provider_request["DeductionAmount"] = payload.deduction_amount
    provider_request["PrincipalAmount"] = principal_amount
    provider_request["TotalInstallment"] = deduction_period

    existing_mandate = (
        db.query(CDASDeductionMandate)
        .filter(
            CDASDeductionMandate.company_id == context.company_id,
            CDASDeductionMandate.loan_id == loan.id,
        )
        .first()
    )
    mandate = existing_mandate or CDASDeductionMandate(
        company_id=context.company_id,
        branch_id=loan.branch_id,
        borrower_id=loan.borrower_id,
        loan_id=loan.id,
        payroll_profile_id=profile.id,
        mandate_number=f"CDAS-{loan.loan_reference}"[:80],
        employee_number=profile.employee_number,
        monthly_deduction=payload.deduction_amount,
        start_date=loan.first_payment_due,
        end_date=None,
        expected_installments=deduction_period,
        deductions_received=0,
        total_expected=principal_amount,
        total_received=0,
        status="draft",
        borrower_consent=True,
        created_by_user_id=context.user.id,
    )
    if existing_mandate is None:
        db.add(mandate)
        db.flush()
    else:
        mandate.payroll_profile_id = profile.id
        mandate.employee_number = profile.employee_number
        mandate.monthly_deduction = payload.deduction_amount
        mandate.start_date = loan.first_payment_due
        mandate.expected_installments = deduction_period
        mandate.total_expected = principal_amount
        mandate.borrower_consent = True

    plan = dict(loan.cdas_collection_plan or {})
    plan["dynamic_top_up_consent"] = bool(payload.dynamic_top_up_consent)
    if payload.dynamic_top_up_consent and payload.dynamic_top_up_maximum is not None:
        plan["dynamic_top_up_maximum"] = str(payload.dynamic_top_up_maximum)
    else:
        plan.pop("dynamic_top_up_maximum", None)
    if partial_collection:
        plan["partial_initial_cdas_schedule"] = {
            "amount_owing_at_registration": str(principal_amount),
            "monthly_deduction": str(payload.deduction_amount),
            "initial_period": deduction_period,
            "scheduled_collection": str(payload.deduction_amount * deduction_period),
            "requires_future_review": True,
        }
    loan.cdas_collection_plan = plan
    db.add(loan)

    environment = _company_cdas_environment(db, context.company_id)
    state = (
        db.query(CdasOfficialMandateState)
        .filter(CdasOfficialMandateState.mandate_id == mandate.id)
        .first()
    )
    if state is None:
        state = CdasOfficialMandateState(
            company_id=context.company_id,
            mandate_id=mandate.id,
            application_id=loan.direct_application_id,
            environment=environment,
            deduction_id=None,
            item_code=str(provider_request["ItemCode"]),
            reference_no=str(provider_request["ReferenceNo"]),
            loan_policy=int(provider_request["LoanPolicy"]),
            principal_amount=principal_amount,
            effective_month=effective_month,
            cdas_status=None,
            lifecycle_status="registration_pending",
            requires_reconciliation=False,
            last_provider_response={},
        )
        db.add(state)
    else:
        if state.deduction_id:
            raise HTTPException(
                status_code=409,
                detail="This loan is already linked to a CDAS DeductionID; use lifecycle management instead of registering it again",
            )
        state.environment = environment
        state.item_code = str(provider_request["ItemCode"])
        state.reference_no = str(provider_request["ReferenceNo"])
        state.principal_amount = principal_amount
        state.effective_month = effective_month
    mandate.status = "submitted"
    mandate.submitted_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    db.refresh(mandate)
    db.refresh(state)

    ledger_request = CdasLifecyclePayload(
        request_type=1,
        deduction_id=0,
        employee_no=str(provider_request["EmployeeNo"]),
        loan_policy=1,
        item_code=str(provider_request["ItemCode"]),
        deduction_amount=provider_request["DeductionAmount"],
        total_installment=int(provider_request["TotalInstallment"]),
        principal_amount=provider_request["PrincipalAmount"],
        effective_month=str(provider_request["EffectiveMonth"]),
        reference_no=str(provider_request["ReferenceNo"]),
    ).ledger_payload()

    try:
        mutation = await _execute_tracked_mutation(
            db=db,
            context=context,
            client=client,
            operation_type="deduction.lifecycle.1",
            audit_action="cdas.loan.registration",
            provider_request=provider_request,
            ledger_request=ledger_request,
            provider_call=lambda: client.add_update_deduction(provider_request),
        )
    except HTTPException as exc:
        state.lifecycle_status = "registration_failed"
        state.last_error = str(exc.detail)
        state.requires_reconciliation = bool(
            isinstance(exc.detail, dict)
            and isinstance(exc.detail.get("operation"), dict)
            and exc.detail["operation"].get("requires_reconciliation")
        )
        state.last_synced_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.commit()
        raise

    provider_response = dict(mutation.get("deduction") or {})
    operation = dict(mutation.get("operation") or {})
    operation_response = operation.get("response_snapshot")
    deduction_id = _first_provider_int(provider_response, "DeductionID", "deductionId", "deduction_id")
    if deduction_id is None and isinstance(operation_response, dict):
        deduction_id = _first_provider_int(operation_response, "DeductionID", "deductionId", "deduction_id")
        if deduction_id is None:
            deduction_id = _first_provider_int(
                operation_response.get("reconciliation"),
                "DeductionID",
                "deductionId",
                "deduction_id",
            )

    provider_status = _first_provider_int(provider_response, "DeductionStatus", "deductionStatus", "deduction_status")
    reconciled = bool(mutation.get("reconciled"))

    state.deduction_id = deduction_id
    state.cdas_status = provider_status or (1 if reconciled else None)
    state.lifecycle_status = "registered" if reconciled else "registration_pending"
    state.last_request_type = 1
    state.requires_reconciliation = not reconciled
    state.last_provider_response = provider_response
    state.last_error = None
    state.last_synced_at = datetime.now(timezone.utc).replace(tzinfo=None)
    if reconciled:
        state.registered_at = state.last_synced_at
        mandate.status = "registered"
    mandate.external_reference = str(deduction_id) if deduction_id is not None else mandate.external_reference

    event = CdasOfficialMandateEvent(
        company_id=context.company_id,
        state_id=state.id,
        actor_user_id=context.user.id,
        event_type="registration",
        request_type=1,
        request_snapshot=ledger_request,
        response_snapshot=provider_response,
        provider_status_code=operation.get("provider_status_code"),
        success=True,
        message="CDAS registration confirmed" if reconciled else "CDAS registration submitted; reconciliation is still required",
        occurred_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(event)
    db.commit()
    db.refresh(state)

    return {
        **mutation,
        "mandate_id": str(mandate.id),
        "official_state_id": str(state.id),
        "deduction_id": state.deduction_id,
        "lifecycle_status": state.lifecycle_status,
    }


@router.get("/loans/{loan_id}/state")
def get_cdas_loan_state(
    loan_id: UUID,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_lending_user(context)
    assert context.company_id is not None

    mandate = (
        db.query(CDASDeductionMandate)
        .filter(
            CDASDeductionMandate.company_id == context.company_id,
            CDASDeductionMandate.loan_id == loan_id,
        )
        .first()
    )
    if not mandate:
        raise HTTPException(status_code=404, detail="This loan has no CDAS mandate")

    state = (
        db.query(CdasOfficialMandateState)
        .filter(
            CdasOfficialMandateState.company_id == context.company_id,
            CdasOfficialMandateState.mandate_id == mandate.id,
        )
        .first()
    )
    if not state:
        raise HTTPException(status_code=404, detail="This loan has no official CDAS provider state")

    return {
        "loan_id": str(loan_id),
        "mandate_id": str(mandate.id),
        "mandate_status": mandate.status,
        "employee_no": mandate.employee_number,
        "monthly_deduction": str(mandate.monthly_deduction),
        "expected_installments": mandate.expected_installments,
        "deduction_id": state.deduction_id,
        "item_code": state.item_code,
        "reference_no": state.reference_no,
        "loan_policy": state.loan_policy,
        "principal_amount": str(state.principal_amount),
        "effective_month": state.effective_month,
        "cdas_status": state.cdas_status,
        "lifecycle_status": state.lifecycle_status,
        "requires_reconciliation": bool(state.requires_reconciliation),
        "last_request_type": state.last_request_type,
        "last_synced_at": state.last_synced_at,
    }



@router.post("/loans/{loan_id}/reconcile")
async def reconcile_linked_cdas_loan(
    loan_id: UUID,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Reconcile the latest unresolved provider mutation for a linked loan."""
    _require_company_manager(context)
    assert context.company_id is not None

    mandate = (
        db.query(CDASDeductionMandate)
        .filter(
            CDASDeductionMandate.company_id == context.company_id,
            CDASDeductionMandate.loan_id == loan_id,
        )
        .first()
    )
    if not mandate:
        raise HTTPException(status_code=404, detail="This loan has no CDAS mandate")
    state = (
        db.query(CdasOfficialMandateState)
        .filter(
            CdasOfficialMandateState.company_id == context.company_id,
            CdasOfficialMandateState.mandate_id == mandate.id,
        )
        .first()
    )
    if not state:
        raise HTTPException(status_code=404, detail="This loan has no official CDAS provider state")

    operation_query = db.query(CdasProviderOperation).filter(
        CdasProviderOperation.company_id == context.company_id,
        CdasProviderOperation.environment == state.environment,
        CdasProviderOperation.state.in_(UNRESOLVED_OPERATION_STATES),
    )
    if state.deduction_id is not None:
        operation_query = operation_query.filter(
            CdasProviderOperation.deduction_id == state.deduction_id
        )
    else:
        operation_query = operation_query.filter(
            CdasProviderOperation.reference_no == state.reference_no
        )
    operation = operation_query.order_by(CdasProviderOperation.created_at.desc()).first()
    if operation is None:
        return {
            "ok": True,
            "reconciled": not bool(state.requires_reconciliation),
            "message": "No unresolved CDAS provider operation exists for this loan.",
            "operation": None,
        }

    try:
        client = get_company_cdas_client(db, context.company_id)
        matched, operation = await reconcile_provider_operation(db, operation=operation, client=client)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CdasError as exc:
        db.refresh(operation)
        raise _cdas_http_error(exc, operation=operation) from exc

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    state.requires_reconciliation = not matched
    state.last_synced_at = now
    if matched:
        response_snapshot = operation.response_snapshot if isinstance(operation.response_snapshot, dict) else {}
        reconciliation_snapshot = response_snapshot.get("reconciliation")
        reconciled_deduction_id = _first_provider_int(
            reconciliation_snapshot,
            "DeductionID",
            "deductionId",
            "deduction_id",
        )
        if reconciled_deduction_id is not None:
            state.deduction_id = reconciled_deduction_id
            mandate.external_reference = str(reconciled_deduction_id)

        if operation.operation_type in {"deduction.settle", "deduction.settle.autopilot"}:
            state.lifecycle_status = "settled"
            state.cdas_status = 7
            state.settled_at = now
            mandate.status = "settled"
            mandate.completed_at = now
        elif operation.operation_type in {"deduction.modify_active", "deduction.modify_active.autopilot"}:
            state.lifecycle_status = "changed"
            state.cdas_status = 10
            mandate.status = "changed"
        elif operation.operation_type.startswith("deduction.lifecycle."):
            request_type = int((operation.request_snapshot or {}).get("RequestType") or 0)
            lifecycle_by_type = {1: ("registered", 1), 3: ("reviewed", 3), 4: ("approved", 4), 6: ("cancelled", 6), 10: ("changed", 10)}
            if request_type in lifecycle_by_type:
                state.lifecycle_status, state.cdas_status = lifecycle_by_type[request_type]
                mandate.status = state.lifecycle_status

    db.commit()
    return {
        "ok": True,
        "reconciled": matched,
        "operation": operation_summary(operation),
        "lifecycle_status": state.lifecycle_status,
        "requires_reconciliation": bool(state.requires_reconciliation),
    }


@router.post("/loans/{loan_id}/lifecycle")
async def change_linked_cdas_loan_lifecycle(
    loan_id: UUID,
    payload: CdasLoanLifecycleConfirmRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Advance an already-linked CDAS deduction without retyping provider identifiers."""
    _require_company_manager(context)
    _require_confirmed(payload.confirmed)
    assert context.company_id is not None

    mandate = (
        db.query(CDASDeductionMandate)
        .filter(
            CDASDeductionMandate.company_id == context.company_id,
            CDASDeductionMandate.loan_id == loan_id,
        )
        .first()
    )
    if not mandate:
        raise HTTPException(status_code=404, detail="This loan has no CDAS mandate")
    state = (
        db.query(CdasOfficialMandateState)
        .filter(
            CdasOfficialMandateState.company_id == context.company_id,
            CdasOfficialMandateState.mandate_id == mandate.id,
        )
        .first()
    )
    if not state or not state.deduction_id:
        raise HTTPException(
            status_code=409,
            detail="This loan is not linked to a confirmed CDAS DeductionID",
        )
    if state.requires_reconciliation:
        raise HTTPException(
            status_code=409,
            detail="Reconcile the previous CDAS operation before submitting another lifecycle change",
        )

    lifecycle = CdasLifecyclePayload(
        request_type=payload.request_type,
        deduction_id=int(state.deduction_id),
        employee_no=mandate.employee_number,
        loan_policy=int(state.loan_policy),
        item_code=state.item_code,
        deduction_amount=mandate.monthly_deduction,
        total_installment=int(mandate.expected_installments),
        principal_amount=state.principal_amount,
        effective_month=state.effective_month,
        reference_no=state.reference_no,
    )
    provider_request = lifecycle.provider_payload()
    ledger_request = lifecycle.ledger_payload()
    client = get_company_cdas_client(db, context.company_id)

    mutation = await _execute_tracked_mutation(
        db=db,
        context=context,
        client=client,
        operation_type=f"deduction.lifecycle.{payload.request_type}",
        audit_action="cdas.loan.lifecycle",
        provider_request=provider_request,
        ledger_request=ledger_request,
        provider_call=lambda: client.add_update_deduction(provider_request),
    )

    reconciled = bool(mutation.get("reconciled"))
    provider_response = dict(mutation.get("deduction") or {})
    status_by_request = {3: ("reviewed", 3), 4: ("approved", 4), 6: ("cancelled", 6), 10: ("changed", 10)}
    lifecycle_status, cdas_status = status_by_request[payload.request_type]
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    state.last_request_type = payload.request_type
    state.last_provider_response = provider_response
    state.last_error = None
    state.last_synced_at = now
    state.requires_reconciliation = not reconciled
    if reconciled:
        state.lifecycle_status = lifecycle_status
        state.cdas_status = cdas_status
        if payload.request_type == 3:
            state.reviewed_at = now
            mandate.status = "reviewed"
        elif payload.request_type == 4:
            state.approved_at = now
            mandate.status = "approved"
        elif payload.request_type == 6:
            state.cancelled_at = now
            mandate.status = "cancelled"
    else:
        state.lifecycle_status = f"{lifecycle_status}_pending"

    db.add(
        CdasOfficialMandateEvent(
            company_id=context.company_id,
            state_id=state.id,
            actor_user_id=context.user.id,
            event_type=f"lifecycle_{payload.request_type}",
            request_type=payload.request_type,
            request_snapshot=ledger_request,
            response_snapshot=provider_response,
            provider_status_code=(mutation.get("operation") or {}).get("provider_status_code"),
            success=True,
            message=(
                f"CDAS lifecycle request {payload.request_type} confirmed"
                if reconciled
                else f"CDAS lifecycle request {payload.request_type} submitted; reconciliation is still required"
            ),
            occurred_at=now,
        )
    )
    db.commit()
    db.refresh(state)

    return {
        **mutation,
        "mandate_id": str(mandate.id),
        "deduction_id": state.deduction_id,
        "lifecycle_status": state.lifecycle_status,
        "cdas_status": state.cdas_status,
    }


@router.post("/loans/{loan_id}/modify-active")
async def modify_linked_cdas_active_deduction(
    loan_id: UUID,
    payload: CdasLinkedModifyRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_company_manager(context)
    _require_confirmed(payload.confirmed)
    assert context.company_id is not None

    mandate = (
        db.query(CDASDeductionMandate)
        .filter(
            CDASDeductionMandate.company_id == context.company_id,
            CDASDeductionMandate.loan_id == loan_id,
        )
        .first()
    )
    if not mandate:
        raise HTTPException(status_code=404, detail="This loan has no CDAS mandate")
    state = (
        db.query(CdasOfficialMandateState)
        .filter(
            CdasOfficialMandateState.company_id == context.company_id,
            CdasOfficialMandateState.mandate_id == mandate.id,
        )
        .first()
    )
    if not state or not state.deduction_id:
        raise HTTPException(status_code=409, detail="This loan is not linked to a confirmed CDAS DeductionID")
    if state.requires_reconciliation:
        raise HTTPException(status_code=409, detail="Reconcile the previous CDAS operation before modifying this deduction")

    modify = CdasModifyActivePayload(
        employee_no=mandate.employee_number,
        item_code=state.item_code,
        total_installment=payload.total_installment,
        deduction_amount=payload.deduction_amount,
        principal_amount=payload.principal_amount,
        deduction_id=int(state.deduction_id),
        effective_date=payload.effective_date,
    )
    provider_request = modify.provider_payload()
    ledger_request = modify.ledger_payload()
    client = get_company_cdas_client(db, context.company_id)

    mutation = await _execute_tracked_mutation(
        db=db,
        context=context,
        client=client,
        operation_type="deduction.modify_active",
        audit_action="cdas.loan.modify_active",
        provider_request=provider_request,
        ledger_request=ledger_request,
        provider_call=lambda: client.modify_active_deduction(provider_request),
    )

    reconciled = bool(mutation.get("reconciled"))
    provider_response = dict(mutation.get("deduction") or {})
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    state.last_request_type = 10
    state.last_provider_response = provider_response
    state.last_error = None
    state.last_synced_at = now
    state.requires_reconciliation = not reconciled
    state.lifecycle_status = "changed" if reconciled else "change_pending"
    if reconciled:
        state.cdas_status = 10
        mandate.monthly_deduction = payload.deduction_amount
        mandate.expected_installments = payload.total_installment
        mandate.total_expected = payload.principal_amount
        mandate.status = "changed"

    db.add(
        CdasOfficialMandateEvent(
            company_id=context.company_id,
            state_id=state.id,
            actor_user_id=context.user.id,
            event_type="modify_active",
            request_type=10,
            request_snapshot=ledger_request,
            response_snapshot=provider_response,
            provider_status_code=(mutation.get("operation") or {}).get("provider_status_code"),
            success=True,
            message="Active CDAS deduction modification confirmed" if reconciled else "Active CDAS deduction modification submitted; reconciliation is still required",
            occurred_at=now,
        )
    )
    db.commit()
    db.refresh(state)

    return {
        **mutation,
        "mandate_id": str(mandate.id),
        "deduction_id": state.deduction_id,
        "lifecycle_status": state.lifecycle_status,
        "cdas_status": state.cdas_status,
    }


@router.post("/loans/{loan_id}/settle")
async def settle_linked_cdas_deduction(
    loan_id: UUID,
    payload: CdasLinkedSettlementRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_company_manager(context)
    _require_confirmed(payload.confirmed)
    assert context.company_id is not None

    mandate = (
        db.query(CDASDeductionMandate)
        .filter(
            CDASDeductionMandate.company_id == context.company_id,
            CDASDeductionMandate.loan_id == loan_id,
        )
        .first()
    )
    if not mandate:
        raise HTTPException(status_code=404, detail="This loan has no CDAS mandate")
    state = (
        db.query(CdasOfficialMandateState)
        .filter(
            CdasOfficialMandateState.company_id == context.company_id,
            CdasOfficialMandateState.mandate_id == mandate.id,
        )
        .first()
    )
    if not state or not state.deduction_id:
        raise HTTPException(status_code=409, detail="This loan is not linked to a confirmed CDAS DeductionID")
    if state.requires_reconciliation:
        raise HTTPException(status_code=409, detail="Reconcile the previous CDAS operation before settling this deduction")

    settlement = CdasSettlementPayload(
        item_code=state.item_code,
        deduction_id=int(state.deduction_id),
        effective_date=payload.effective_date,
        employee_no=mandate.employee_number,
        settlement_reason=payload.settlement_reason,
    )
    provider_request = settlement.provider_payload()
    ledger_request = settlement.ledger_payload()
    client = get_company_cdas_client(db, context.company_id)

    mutation = await _execute_tracked_mutation(
        db=db,
        context=context,
        client=client,
        operation_type="deduction.settle",
        audit_action="cdas.loan.settlement",
        provider_request=provider_request,
        ledger_request=ledger_request,
        provider_call=lambda: client.settle_deduction(provider_request),
    )

    reconciled = bool(mutation.get("reconciled"))
    provider_response = dict(mutation.get("deduction") or {})
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    state.last_request_type = 7
    state.last_provider_response = provider_response
    state.last_error = None
    state.last_synced_at = now
    state.requires_reconciliation = not reconciled
    state.lifecycle_status = "settled" if reconciled else "settlement_pending"
    if reconciled:
        state.cdas_status = 7
        state.settled_at = now
        mandate.status = "settled"
        mandate.completed_at = now

    db.add(
        CdasOfficialMandateEvent(
            company_id=context.company_id,
            state_id=state.id,
            actor_user_id=context.user.id,
            event_type="settlement",
            request_type=7,
            request_snapshot=ledger_request,
            response_snapshot=provider_response,
            provider_status_code=(mutation.get("operation") or {}).get("provider_status_code"),
            success=True,
            message="CDAS settlement confirmed" if reconciled else "CDAS settlement submitted; reconciliation is still required",
            occurred_at=now,
        )
    )
    db.commit()
    db.refresh(state)

    return {
        **mutation,
        "mandate_id": str(mandate.id),
        "deduction_id": state.deduction_id,
        "lifecycle_status": state.lifecycle_status,
        "cdas_status": state.cdas_status,
    }


@router.get("/operations")
def list_cdas_operations(
    state: str | None = Query(default=None, max_length=40),
    unresolved_only: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    search: str | None = Query(default=None, max_length=120),
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Return the company's local CDAS mutation ledger without contacting CDAS."""
    _require_company_manager(context)
    assert context.company_id is not None
    query = db.query(CdasProviderOperation).filter(CdasProviderOperation.company_id == context.company_id)
    if state:
        query = query.filter(CdasProviderOperation.state == state.strip().lower())
    if unresolved_only:
        query = query.filter(CdasProviderOperation.state.in_(UNRESOLVED_OPERATION_STATES))
    term = (search or "").strip()
    if term:
        pattern = "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        query = query.filter(or_(
            CdasProviderOperation.employee_no.ilike(pattern, escape="\\"),
            CdasProviderOperation.reference_no.ilike(pattern, escape="\\"),
            CdasProviderOperation.operation_type.ilike(pattern, escape="\\"),
            CdasProviderOperation.state.ilike(pattern, escape="\\"),
            cast(CdasProviderOperation.deduction_id, String).ilike(pattern, escape="\\"),
            cast(CdasProviderOperation.id, String).ilike(pattern, escape="\\"),
            cast(CdasProviderOperation.actor_user_id, String).ilike(pattern, escape="\\"),
        ))
    total = query.count()
    rows = query.order_by(CdasProviderOperation.created_at.desc(), CdasProviderOperation.id.desc()).offset(offset).limit(limit).all()
    actor_ids = {row.actor_user_id for row in rows if row.actor_user_id is not None}
    staff_names: dict[UUID, str] = {}
    if actor_ids:
        staff = (
            db.query(CompanyStaff.user_id, Person.first_name, Person.last_name)
            .join(Person, Person.user_id == CompanyStaff.user_id)
            .filter(
                CompanyStaff.company_id == context.company_id,
                CompanyStaff.user_id.in_(actor_ids),
            )
            .all()
        )
        staff_names = {
            user_id: " ".join(part for part in (first_name, last_name) if part).strip()
            for user_id, first_name, last_name in staff
        }
    items = []
    for row in rows:
        item = operation_summary(row)
        item["actor_name"] = staff_names.get(row.actor_user_id) or None
        items.append(item)
    return {"items": items, "count": len(items), "total": total, "offset": offset, "limit": limit, "has_more": offset + len(items) < total}


@router.get("/operations/{operation_id}")
def get_cdas_operation(
    operation_id: UUID,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_company_manager(context)
    assert context.company_id is not None
    row = db.query(CdasProviderOperation).filter(
        CdasProviderOperation.id == operation_id,
        CdasProviderOperation.company_id == context.company_id,
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="CDAS operation not found")
    return operation_summary(row)


@router.post("/operations/{operation_id}/reconcile")
async def reconcile_cdas_operation(
    operation_id: UUID,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Read CDAS to reconcile one mutation; this endpoint never replays a write."""
    _require_company_manager(context)
    assert context.company_id is not None
    operation = db.query(CdasProviderOperation).filter(
        CdasProviderOperation.id == operation_id,
        CdasProviderOperation.company_id == context.company_id,
    ).one_or_none()
    if operation is None:
        raise HTTPException(status_code=404, detail="CDAS operation not found")

    current_environment = _company_cdas_environment(db, context.company_id)
    if operation.environment != current_environment:
        raise HTTPException(
            status_code=409,
            detail="This CDAS operation belongs to a different provider environment",
        )

    try:
        client = get_company_cdas_client(db, context.company_id)
        matched, operation = await reconcile_provider_operation(db, operation=operation, client=client)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CdasError as exc:
        db.refresh(operation)
        raise _cdas_http_error(exc, operation=operation) from exc

    return {"ok": True, "reconciled": matched, "operation": operation_summary(operation)}


@router.post("/employees/verify")
async def verify_cdas_employee(
    payload: CdasEmployeeLookupRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_lending_user(context)
    assert context.company_id is not None
    environment = _prepare_cdas_business_operation(db, company_id=context.company_id, operation_type="employee_verification")
    try:
        client = get_company_cdas_client(db, context.company_id)
        employee = await client.get_employee_details(payload.employee_no)
    except CdasError as exc:
        raise _cdas_http_error(exc) from exc
    _record_cdas_business_operation(
        db,
        context=context,
        environment=environment,
        operation_type="employee_verification",
        source_reference=payload.employee_no.strip(),
    )
    return {"ok": True, "employee": employee}


@router.post("/applications/{application_id}/verify-employee")
async def verify_cdas_employee_for_application(
    application_id: UUID,
    payload: CdasEmployeeLookupRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Verify one application's borrower against CDAS and store the local payroll link."""
    _require_lending_user(context)
    assert context.company_id is not None

    application = (
        db.query(DirectLoanApplication)
        .filter(
            DirectLoanApplication.id == application_id,
            DirectLoanApplication.company_id == context.company_id,
        )
        .first()
    )
    if not application:
        raise HTTPException(status_code=404, detail="Loan application not found")
    assert_branch_scope(context, application.branch_id)

    environment = _prepare_cdas_business_operation(db, company_id=context.company_id, operation_type="employee_verification")
    try:
        client = get_company_cdas_client(db, context.company_id)
        employee = await client.get_employee_details(payload.employee_no)
    except CdasError as exc:
        raise _cdas_http_error(exc) from exc

    requested_employee_no = payload.employee_no.strip()
    returned_employee_no = str(employee.get("EmployeeNo") or "").strip()
    if returned_employee_no.casefold() != requested_employee_no.casefold():
        raise HTTPException(
            status_code=502,
            detail="CDAS returned a different employee number than the one requested",
        )

    profile = (
        db.query(CDASPayrollProfile)
        .filter(
            CDASPayrollProfile.company_id == context.company_id,
            CDASPayrollProfile.borrower_id == application.borrower_id,
        )
        .first()
    )
    if not profile:
        profile = CDASPayrollProfile(
            company_id=context.company_id,
            borrower_id=application.borrower_id,
            branch_id=application.branch_id,
            employee_number=returned_employee_no,
            ministry_department=employee.get("Department"),
            employment_status="active",
            verified=True,
            verified_at=datetime.now(timezone.utc),
            verified_by_user_id=context.user.id,
            verification_reference="CDAS employee details",
            verification_notes="Verified using CDAS /api/employee/getDetails (Third Party API v1.5).",
        )
        db.add(profile)
    else:
        profile.branch_id = application.branch_id
        profile.employee_number = returned_employee_no
        profile.ministry_department = employee.get("Department")
        profile.verified = True
        profile.verified_at = datetime.now(timezone.utc)
        profile.verified_by_user_id = context.user.id
        profile.verification_reference = "CDAS employee details"
        profile.verification_notes = "Verified using CDAS /api/employee/getDetails (Third Party API v1.5)."

    db.commit()
    db.refresh(profile)
    _record_cdas_business_operation(
        db,
        context=context,
        environment=environment,
        operation_type="employee_verification",
        source_reference=str(application.id),
    )
    return {
        "ok": True,
        "application_id": str(application.id),
        "borrower_id": str(application.borrower_id),
        "employee": employee,
        "payroll_profile": {
            "id": str(profile.id),
            "employee_number": profile.employee_number,
            "verified": bool(profile.verified),
            "verified_at": profile.verified_at,
            "department": profile.ministry_department,
        },
    }


@router.post("/clients/{account_id}/affordability-report", status_code=201)
async def issue_client_cdas_affordability_report(
    account_id: UUID,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Fetch current CDAS data and store an immutable, confidential borrower PDF.

    Never accept the employee number or affordability amount from the browser.
    All reads use the selected company profile and existing CDAS billing gates.
    """
    return await _issue_client_cdas_affordability_report(account_id, context, db)


async def _issue_client_cdas_affordability_report(account_id, context, db, *,
        _bulk_recheck=None, _expected_environment=None, _expected_employee_number=None, _bulk_finish=None):
    _require_lending_user(context)
    account = company_client_or_404(
        db, account_id=account_id, company_id=context.company_id,
    )
    assert_branch_scope(context, account.branch_id)
    profile = (
        db.query(CDASPayrollProfile)
        .filter(
            CDASPayrollProfile.company_id == context.company_id,
            CDASPayrollProfile.borrower_id == account.borrower_id,
        )
        .first()
    )
    if not profile or not str(profile.employee_number or "").strip():
        raise HTTPException(status_code=409, detail="The borrower has no CDAS employee number on file")
    # Legacy/imported government payroll accounts may predate the borrower
    # employment-type field. The company- and borrower-scoped payroll profile
    # is the authoritative link; CDAS itself is re-verified below before issue.

    employee_no = str(profile.employee_number).strip()
    if _expected_employee_number is not None and employee_no != _expected_employee_number.strip():
        raise HTTPException(409, "Payroll identity changed")
    if _bulk_recheck:
        _bulk_recheck()
    client = (get_company_cdas_client(db, context.company_id, expected_environment=_expected_environment)
              if _expected_environment is not None else get_company_cdas_client(db, context.company_id))
    environment = _prepare_cdas_business_operation(
        db, company_id=context.company_id, operation_type="employee_verification",
    )
    if _expected_environment is not None and environment != _expected_environment:
        raise HTTPException(409, "CDAS environment changed")
    try:
        employee = await client.get_employee_details(employee_no)
    except CdasError as exc:
        raise _cdas_http_error(exc) from exc
    returned_no = str(employee.get("EmployeeNo") or "").strip()
    if not returned_no or returned_no.casefold() != employee_no.casefold():
        raise HTTPException(status_code=502, detail="CDAS employee identity did not match the stored borrower payroll number")
    _record_cdas_business_operation(
        db, context=context, environment=environment,
        operation_type="employee_verification", source_reference=employee_no,
    )

    if _bulk_recheck:
        _bulk_recheck()
    affordability_environment = _prepare_cdas_business_operation(
        db, company_id=context.company_id, operation_type="affordability",
    )
    if _expected_environment is not None and affordability_environment != _expected_environment:
        raise HTTPException(409, "CDAS environment changed")
    try:
        affordability = Decimal(str(await client.check_affordability(employee_no)))
    except CdasError as exc:
        raise _cdas_http_error(exc) from exc
    if not affordability.is_finite() or affordability < 0:
        raise HTTPException(status_code=502, detail="CDAS returned invalid affordability")
    _record_cdas_business_operation(
        db, context=context, environment=affordability_environment,
        operation_type="affordability", source_reference=employee_no,
    )

    if _bulk_recheck:
        _bulk_recheck()
    deduction_environment = _prepare_cdas_business_operation(
        db, company_id=context.company_id, operation_type="deduction_lookup",
    )
    if _expected_environment is not None and deduction_environment != _expected_environment:
        raise HTTPException(409, "CDAS environment changed")
    try:
        deductions = await client.view_all_deductions(employee_no)
    except CdasError as exc:
        raise _cdas_http_error(exc) from exc
    _record_cdas_business_operation(
        db, context=context, environment=deduction_environment,
        operation_type="deduction_lookup", source_reference=employee_no,
    )
    if not isinstance(deductions, list):
        raise HTTPException(status_code=502, detail="CDAS returned an unexpected deduction response")

    if _bulk_recheck:
        _bulk_recheck()
    person = account.borrower.user.person
    name = " ".join(part for part in (
        person.first_name, person.middle_name, person.last_name,
    ) if part)
    assessed_at = datetime.now(timezone.utc)
    report_ref = f"CDAS-AFF-{assessed_at:%Y%m%d}-{uuid4().hex[:10].upper()}"
    content = build_client_cdas_affordability_pdf(
        db=db, company=account.company, client_name=name,
        client_reference=account.account_reference,
        employee_no=employee_no, employee=employee,
        affordability=affordability, deductions=deductions,
        assessed_at=assessed_at, reference=report_ref, environment=environment,
    )
    record = store_bytes(
        db, content=content,
        original_name=f"{report_ref}.pdf",
        mime_type="application/pdf",
        owner_user_id=context.user.id,
        company_id=context.company_id,
        branch_id=account.branch_id,
        category="borrower_cdas_affordability",
        visibility="private",
        description=f"CDAS affordability assessment {report_ref}; assessed {assessed_at.isoformat()}",
        linked_entity_type="company_borrower_account",
        linked_entity_id=str(account.id),
        is_confidential=True,
    )
    result = {
        "ok": True,
        "file_id": str(record.id),
        "reference": report_ref,
        "filename": record.original_name,
        "assessed_at": assessed_at.isoformat(),
        "affordability": str(affordability),
        "deduction_count": len(deductions),
    }
    if _bulk_finish:
        _bulk_finish(result)
    db.commit()
    return result


@router.post("/employees/affordability")
async def check_cdas_affordability(
    payload: CdasEmployeeLookupRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_lending_user(context)
    assert context.company_id is not None
    environment = _prepare_cdas_business_operation(db, company_id=context.company_id, operation_type="affordability")
    try:
        client = get_company_cdas_client(db, context.company_id)
        affordability = await client.check_affordability(payload.employee_no)
    except CdasError as exc:
        raise _cdas_http_error(exc) from exc
    _record_cdas_business_operation(db, context=context, environment=environment, operation_type="affordability", source_reference=payload.employee_no.strip())
    return {"ok": True, "affordability": affordability}


def _affordable_exact_cdas_schedule(*, amount_owing: Decimal, affordability: Decimal) -> tuple[Decimal, int] | None:
    """Find the fewest equal monthly deductions, to the cent, within CDAS limits."""
    cents = int((amount_owing * 100).to_integral_value())
    affordable_cents = int((affordability * 100).to_integral_value(rounding="ROUND_FLOOR"))
    if cents <= 0 or affordable_cents <= 0:
        return None
    for months in range(1, 601):
        payment_cents, remainder = divmod(cents, months)
        if remainder == 0 and 0 < payment_cents <= affordable_cents:
            return Decimal(payment_cents) / 100, months
    return None


def _employee_cdas_registration_decision(
    *, profile: CDASPayrollProfile | None, loan: ClientCompanyLoan | None,
    affordability: Any, discovery_reason: str,
) -> tuple[bool, str | None]:
    """Separate discovery from permission to submit a payroll deduction."""
    if discovery_reason:
        return False, discovery_reason
    if loan is None:
        return False, "No approved or active LoanHub loan found"
    if profile is None or not profile.verified:
        return False, "A verified CDAS payroll profile is required"
    if not loan.cdas_collection_enabled:
        return False, "CDAS collection is not enabled for this loan"
    available = Decimal(str(affordability or 0))
    balance = Decimal(str(loan.balance or 0)).quantize(Decimal("0.01"))
    if available <= 0:
        return False, "No CDAS affordability is available for payroll deduction"
    if balance <= 0:
        return False, "No outstanding loan balance remains to deduct"
    affordable = min(available.quantize(Decimal("0.01"), rounding=ROUND_FLOOR), balance)
    if affordable <= 0:
        return False, "The CDAS affordability is too small for a cent-value deduction"
    # A valid *partial* initial term can be modified later only under a
    # separately consented variable-deduction mandate and provider acceptance.
    return True, None


def _discover_employee_loan_for_review(
    db: Session, *, company_id: UUID, employee_no: str
) -> tuple[CDASPayrollProfile | None, ClientCompanyLoan | None, str]:
    """Discover existing loans for display only; never grant CDAS registration rights.

    A verified CDAS payroll profile is authoritative. If it is missing, an
    exact employee-number match in the company employment profile can surface
    a *candidate* for manual verification, but must not authorise registration.
    """
    number = employee_no.strip()
    profiles = db.query(CDASPayrollProfile).filter(
        CDASPayrollProfile.company_id == company_id,
        CDASPayrollProfile.employee_number == number,
    ).all()
    # Cross-check both sources: conflicting borrower identities must not be guessed.
    employment = db.query(BorrowerEmploymentProfile).filter(
        BorrowerEmploymentProfile.company_id == company_id,
        BorrowerEmploymentProfile.employee_number == number,
    ).all()
    borrower_ids = {p.borrower_id for p in profiles} | {row.borrower_id for row in employment}
    if len(borrower_ids) != 1:
        return None, None, ("Ambiguous employee-to-borrower mapping; verify the payroll identity"
                            if borrower_ids else "No company loan linked to this employee number")
    borrower_id = next(iter(borrower_ids))
    profile = next((p for p in profiles if p.borrower_id == borrower_id), None)
    candidate = db.query(ClientCompanyLoan).filter(
        ClientCompanyLoan.company_id == company_id,
        ClientCompanyLoan.borrower_id == borrower_id,
        ClientCompanyLoan.status.in_([LoanStatus.APPROVED, LoanStatus.ACTIVE]),
    ).order_by(
        ClientCompanyLoan.cdas_collection_enabled.desc(),
        ClientCompanyLoan.approved_at.desc().nullslast(),
        ClientCompanyLoan.id.desc(),
    ).first()
    if candidate is None:
        return profile, None, "No approved or active company loan found for this employee"
    if profile is None or not profile.verified:
        return profile, candidate, "Loan found, but the employee's CDAS payroll profile must be verified first"
    if not candidate.cdas_collection_enabled:
        return profile, candidate, "Loan found, but CDAS collection has not been enabled for this loan"
    return profile, candidate, ""


@router.post("/employees/registration-context")
async def get_employee_registration_context(
    payload: CdasEmployeeLookupRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Resolve one employee to live CDAS affordability and an eligible LoanHub loan."""
    _require_company_manager(context)
    assert context.company_id is not None
    employee_no = payload.employee_no.strip()

    environment = _prepare_cdas_business_operation(
        db,
        company_id=context.company_id,
        operation_type="employee_verification",
    )
    client = get_company_cdas_client(db, context.company_id)
    try:
        employee = await client.get_employee_details(employee_no)
    except CdasError as exc:
        raise _cdas_http_error(exc) from exc

    returned_employee_no = str(employee.get("EmployeeNo") or "").strip()
    if returned_employee_no.casefold() != employee_no.casefold():
        raise HTTPException(
            status_code=502,
            detail="CDAS returned a different employee number than the one requested",
        )

    try:
        affordability = await client.check_affordability(employee_no)
        existing_deductions = await client.view_all_deductions(employee_no)
    except CdasError as exc:
        raise _cdas_http_error(exc) from exc

    _record_cdas_business_operation(
        db,
        context=context,
        environment=environment,
        operation_type="employee_verification",
        source_reference=employee_no,
    )
    _record_cdas_business_operation(
        db,
        context=context,
        environment=environment,
        operation_type="affordability",
        source_reference=employee_no,
    )

    _record_cdas_business_operation(
        db,
        context=context,
        environment=environment,
        operation_type="deduction_lookup",
        source_reference=employee_no,
    )

    profile, loan, discovery_reason = _discover_employee_loan_for_review(
        db,
        company_id=context.company_id,
        employee_no=employee_no,
    )
    can_register, reason = _employee_cdas_registration_decision(
        profile=profile,
        loan=loan,
        affordability=affordability,
        discovery_reason=discovery_reason,
    )

    matched_loan = None
    if loan is not None:
        matched_loan = {
            "loan_id": str(loan.id),
            "loan_reference": loan.loan_reference,
            "folio_number": loan.folio_number,
            "monthly_installment": str(loan.installment_amount or 0),
            "cdas_enabled": bool(loan.cdas_collection_enabled),
            "principal_amount": str(loan.principal_amount or 0),
            "total_repayable": str(loan.total_repayable or 0),
            "balance": str(loan.balance or 0),
            "amount_owing": str(loan.balance or 0),
            "status": loan.status.value if hasattr(loan.status, "value") else str(loan.status),
            "first_payment_due": loan.first_payment_due.isoformat() if loan.first_payment_due else None,
        }

    return {
        "ok": True,
        "employee": employee,
        "affordability": affordability,
        "existing_deductions": existing_deductions,
        "existing_deduction_count": len(existing_deductions),
        "payroll_profile_found": profile is not None,
        "matched_loan": matched_loan,
        "can_register": can_register,
        "reason": reason,
    }


@router.post("/deductions/all")
async def view_all_cdas_deductions(
    payload: CdasEmployeeLookupRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_lending_user(context)
    assert context.company_id is not None
    environment = _prepare_cdas_business_operation(db, company_id=context.company_id, operation_type="deduction_lookup")
    try:
        client = get_company_cdas_client(db, context.company_id)
        deductions = await client.view_all_deductions(payload.employee_no)
    except CdasError as exc:
        raise _cdas_http_error(exc) from exc
    _record_cdas_business_operation(db, context=context, environment=environment, operation_type="deduction_lookup", source_reference=payload.employee_no.strip())
    return {"ok": True, "deductions": deductions}


@router.post("/deductions/own")
async def view_own_cdas_deductions(
    payload: CdasOwnDeductionLookupRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_lending_user(context)
    assert context.company_id is not None
    environment = _prepare_cdas_business_operation(db, company_id=context.company_id, operation_type="deduction_lookup")
    try:
        client = get_company_cdas_client(db, context.company_id)
        deductions = await client.view_own_deductions(payload.employee_no, payload.deduction_status)
    except CdasError as exc:
        raise _cdas_http_error(exc) from exc
    _record_cdas_business_operation(db, context=context, environment=environment, operation_type="deduction_lookup", source_reference=payload.employee_no.strip())
    return {"ok": True, "deductions": deductions}


@router.post("/deductions/active-approved")
async def get_active_approved_cdas_deduction(
    payload: CdasEmployeeLookupRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_lending_user(context)
    assert context.company_id is not None
    environment = _prepare_cdas_business_operation(db, company_id=context.company_id, operation_type="deduction_lookup")
    try:
        client = get_company_cdas_client(db, context.company_id)
        deduction = await client.get_active_and_approved_deduction(payload.employee_no)
    except CdasError as exc:
        raise _cdas_http_error(exc) from exc
    _record_cdas_business_operation(db, context=context, environment=environment, operation_type="deduction_lookup", source_reference=payload.employee_no.strip())
    return {"ok": True, "deduction": deduction}


@router.post("/deductions/direct-register")
async def register_direct_employee_deduction(
    payload: CdasDirectEmployeeRegistrationRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Register a deduction only when the employee resolves to an eligible LoanHub loan."""
    _require_company_manager(context)
    _require_confirmed(payload.confirmed)
    if not payload.authorization_confirmed:
        raise HTTPException(
            status_code=409,
            detail="Confirm the employee's payroll-deduction authorization before CDAS registration",
        )
    assert context.company_id is not None

    profile, loan = _matching_cdas_loan_for_employee(
        db,
        company_id=context.company_id,
        employee_no=payload.employee_no,
    )
    if not profile or not loan:
        raise HTTPException(
            status_code=409,
            detail="No eligible approved or active CDAS-enabled LoanHub loan was found for this employee",
        )

    return await register_cdas_deduction_for_loan(
        loan.id,
        CdasLoanRegistrationConfirmRequest(
            deduction_amount=payload.deduction_amount,
            confirmed=payload.confirmed,
            borrower_consent=payload.authorization_confirmed,
        ),
        context,
        db,
    )


@router.post("/deductions/lifecycle")
async def change_cdas_deduction_lifecycle(
    payload: CdasDeductionLifecycleRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_company_manager(context)
    _require_confirmed(payload.confirmed)
    assert context.company_id is not None
    client = get_company_cdas_client(db, context.company_id)
    provider_request = payload.provider_payload()
    ledger_request = payload.ledger_payload()
    return await _execute_tracked_mutation(
        db=db,
        context=context,
        client=client,
        operation_type=f"deduction.lifecycle.{payload.request_type}",
        audit_action="cdas.deduction.lifecycle",
        provider_request=provider_request,
        ledger_request=ledger_request,
        provider_call=lambda: client.add_update_deduction(provider_request),
    )


@router.post("/deductions/modify-active")
async def modify_active_cdas_deduction(
    payload: CdasModifyActiveDeductionRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_company_manager(context)
    _require_confirmed(payload.confirmed)
    assert context.company_id is not None
    client = get_company_cdas_client(db, context.company_id)
    provider_request = payload.provider_payload()
    ledger_request = payload.ledger_payload()
    return await _execute_tracked_mutation(
        db=db,
        context=context,
        client=client,
        operation_type="deduction.modify_active",
        audit_action="cdas.deduction.modify_active",
        provider_request=provider_request,
        ledger_request=ledger_request,
        provider_call=lambda: client.modify_active_deduction(provider_request),
    )


@router.post("/deductions/settle")
async def settle_cdas_deduction(
    payload: CdasSettleDeductionRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_company_manager(context)
    _require_confirmed(payload.confirmed)
    assert context.company_id is not None
    client = get_company_cdas_client(db, context.company_id)
    provider_request = payload.provider_payload()
    ledger_request = payload.ledger_payload()
    return await _execute_tracked_mutation(
        db=db,
        context=context,
        client=client,
        operation_type="deduction.settle",
        audit_action="cdas.deduction.settle",
        provider_request=provider_request,
        ledger_request=ledger_request,
        provider_call=lambda: client.settle_deduction(provider_request),
    )


@router.post("/documents")
async def get_cdas_document(
    payload: CdasDocumentRequest,
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    _require_company_manager(context)
    assert context.company_id is not None
    environment = _prepare_cdas_business_operation(db, company_id=context.company_id, operation_type="document")
    try:
        client = get_company_cdas_client(db, context.company_id)
        document = await client.get_document(
            year=payload.year,
            month=payload.month,
            document_type=payload.document_type,
        )
    except CdasError as exc:
        # CDAS sometimes responds with a bare HTTP 400 rather than a
        # descriptive body. Preserve its status and do not pretend a document
        # exists or silently retry a metered provider request.
        if exc.status_code == 400 and exc.message.strip() == "CDAS request failed with status 400":
            raise HTTPException(
                status_code=400,
                detail={
                    "provider": "CDAS",
                    "code": 400,
                    "provider_error_code": "CDAS_DOCUMENT_REQUEST_REJECTED",
                    "category": "provider",
                    "retryable": False,
                    "message": (
                        f"CDAS rejected the {payload.year}-{payload.month:02d} "
                        f"{'output file' if payload.document_type == 1 else 'statement'} request "
                        "with HTTP 400, without a specific explanation. "
                        "Confirm the reporting month and document type with CDAS. "
                        "This does not mean LoanHub retrieved a statement."
                    ),
                    "action": "Select a completed reporting month or contact CDAS support with the requested year, month and document type.",
                },
            ) from exc
        raise _cdas_http_error(exc) from exc
    _record_cdas_business_operation(
        db,
        context=context,
        environment=environment,
        operation_type="document",
        source_reference=f"{payload.year:04d}-{payload.month:02d}:{payload.document_type}",
    )
    return {"ok": True, "document": document}


@router.get("/transactions")
def get_company_cdas_transactions(
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
    limit: int = 200,
):
    _require_company_manager(context)
    assert context.company_id is not None
    return list_cdas_payg_transactions(db, company_id=context.company_id, limit=limit)



@router.get("/invoices")
def get_company_cdas_invoices(
    context: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
    limit: int = Query(default=100, ge=1, le=500),
):
    _require_company_manager(context)
    assert context.company_id is not None
    return list_cdas_invoices(db, company_id=context.company_id, limit=limit)
