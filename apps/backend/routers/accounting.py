from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.access_control import (
    COMPANY_MANAGEMENT_ROLES,
    FINANCE_ROLES,
    CASHIER_ROLES,
    TenantContext,
    get_user_context,
    require_tenant_roles,
)
from database.models.accounting import AccountingAccount, JournalEntry, JournalLine
from database.models.branch import CompanyBranch
from database.models.client_loan_company import ClientCompanyLoan
from database.models.company import LoanCompany
from database.models.company_operating_system import CompanyOperatingRecord
from database.models.payment import PaymentTransaction
from database.models.enums import UserRole, PaymentStatus, PaymentPurpose, PaymentDirection
from database.models.governance_control import ApprovalRequest, BankStatementLine
from database.models.reconciliation import ReconciliationBatch
from database.schemas.accounting import (
    AccountingAccountCreate,
    AccountingAccountRead,
    AccountingAccountUpdate,
    AccountingDashboardRead,
    AccruedIncomeAdjustmentCreate,
    CorporationTaxCreate,
    DividendPaymentCreate,
    LoanNoteIssueCreate,
    ShareIssueCreate,
    AccrualAdjustmentCreate,
    DepreciationAdjustmentCreate,
    DoubtfulDebtAllowanceCreate,
    ExpensePostCreate,
    FinancialStatementLine,
    FixedAssetCreate,
    FixedAssetDepreciationRun,
    ElectronicClearingSettlementCreate,
    FixedAssetDisposeCreate,
    FixedAssetRead,
    FinancialStatementRead,
    InventoryValuationRequest,
    CapitalExpenditureAssessment,
    JournalEntryCreate,
    JournalEntryRead,
    LedgerLineRead,
    LedgerRead,
    LoanWriteOffCreate,
    FinancialPlanCreate,
    MonthEndAdjustmentDraftCreate,
    OpeningBalanceMigrationCreate,
    WrittenOffLoanRecoveryCreate,
    PrepaymentAdjustmentCreate,
    PeriodAdjustmentReversalCreate,
    TrialBalanceLine,
    TrialBalanceRead,
    TreasuryCommitmentCreate,
    TreasuryForecastRequest,
    SuspenseCorrectionCreate,
    VatTransactionCreate,
)
from services.financial_books_reconciliation import reconcile_books_pack
from database.session import get_db
from services.accounting_service import (
    accounting_business_date,
    accounting_error_diagnostics,
    accounting_modern_practice_readiness,
    asset_payload,
    bank_settlement_chain,
    books_of_original_entry,
    create_fixed_asset,
    calculate_fixed_asset_depreciation,
    create_entry,
    assess_capital_expenditure,
    ensure_chart,
    entry_query,
    cash_flow_statement,
    fixed_asset_query,
    financial_ratio_analysis,
    ledger_rows,
    loan_receivables_control_reconciliation,
    post_accrual_adjustment,
    post_accrued_income_adjustment,
    post_corporation_tax_charge,
    post_dividend_payment,
    post_depreciation_adjustment,
    post_doubtful_debt_allowance,
    post_expense,
    post_codes,
    post_prepayment_adjustment,
    reverse_period_adjustment,
    post_vat_transaction,
    post_suspense_correction,
    post_fixed_asset_depreciation,
    post_loan_write_off,
    post_loan_note_issue,
    post_share_issue,
    record_written_off_loan_recovery,
    dispose_fixed_asset,
    electronic_clearing_aging,
    electronic_clearing_reconciliation,
    depreciate_all_fixed_assets_for_period,
    period_close_pack,
    month_end_control_pack,
    create_financial_plan,
    approve_financial_plan,
    financial_plan_payload,
    financial_plan_variance,
    create_rolling_forecast_from_plan,
    prepare_month_end_adjustment_draft,
    prepare_due_adjustment_reversal_drafts,
    record_electronic_clearing_settlement,
    receipts_and_payments_summary,
    scope_key,
    source_book_traceability,
    statement_of_changes_in_equity as statement_of_changes_in_equity_data,
    incomplete_records_control,
    transaction_accounting_coverage,
    accounting_audit_compliance_pack,
    create_treasury_commitment,
    approve_treasury_commitment,
    treasury_commitment_payload,
    treasury_cash_forecast,
    treasury_stress_test,
    validate_postable_entry,
    value_inventory_lower_of_cost_and_nrv,
    year_end_closing_preview,
    prepare_year_end_closing_draft,
    cancel_year_end_closing_draft,
)


from services.financial_books_export_service import (
    build_financial_books_pdf,
    build_financial_books_xlsx,
)


router = APIRouter(prefix="/accounting", tags=["Accounting"])

@router.get("/daily-finance/report")
def daily_finance_report(
    from_date: date,
    to_date: date,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    if not context.is_platform_admin:
        require_tenant_roles(context, READ_ROLES | CASHIER_ROLES)
    company_id = resolve_scope(context, None)
    branch = resolve_branch_scope(db, context, company_id, branch_id)
    if from_date > to_date or (to_date - from_date).days > 370:
        raise HTTPException(status_code=422, detail="Choose a valid reporting period of no more than 371 days")

    def payment_summary(purpose: PaymentPurpose, direction: PaymentDirection):
        query = db.query(func.coalesce(func.sum(PaymentTransaction.amount), 0), func.count(PaymentTransaction.id)).filter(
            PaymentTransaction.company_id == company_id,
            PaymentTransaction.purpose == purpose,
            PaymentTransaction.direction == direction,
            PaymentTransaction.status == PaymentStatus.SUCCEEDED,
            PaymentTransaction.completed_at.isnot(None),
            func.date(PaymentTransaction.completed_at) >= from_date,
            func.date(PaymentTransaction.completed_at) <= to_date,
        )
        if branch:
            query = query.filter(or_(
                PaymentTransaction.loan.has(ClientCompanyLoan.branch_id == branch),
                PaymentTransaction.cash_transaction.has(branch_id=branch),
            ))
        total, count = query.one()
        return {"amount": str(total), "count": int(count)}

    def journal_summary(reference_type: str):
        key, _ = scope_key(company_id)
        query = db.query(func.coalesce(func.sum(JournalEntry.total_debit), 0), func.count(JournalEntry.id)).filter(
            JournalEntry.scope_key == key,
            JournalEntry.status == "posted",
            JournalEntry.reference_type == reference_type,
            JournalEntry.entry_date >= from_date,
            JournalEntry.entry_date <= to_date,
        )
        if branch:
            query = query.filter(JournalEntry.branch_id == branch)
        total, count = query.one()
        return {"amount": str(total), "count": int(count)}
    return {
        "from_date": from_date.isoformat(), "to_date": to_date.isoformat(),
        "branch_id": str(branch) if branch else None,
        "disbursements": payment_summary(PaymentPurpose.LOAN_DISBURSEMENT, PaymentDirection.OUTBOUND),
        "repayments": payment_summary(PaymentPurpose.LOAN_REPAYMENT, PaymentDirection.INBOUND),
        "expenses": journal_summary("expense"),
        "legacy_folio_receipts": journal_summary("legacy_folio_receipt"),
        "basis": "Completed successful payment timestamps and posted journal dates; outstanding pending/unverified items excluded.",
    }


class DailyCashOpen(BaseModel):
    business_date: date
    branch_id: UUID | None = None
    counted_opening: Decimal = Field(ge=0, decimal_places=2)
    note: str | None = Field(default=None, max_length=500)


class DailyCashFloatTopUp(BaseModel):
    amount: Decimal = Field(gt=0, decimal_places=2)
    source: str = Field(pattern="^(owner_float|bank_withdrawal|other)$")
    reference: str = Field(min_length=4, max_length=100)
    reason: str = Field(min_length=5, max_length=500)


@router.post("/daily-cash/{session_id}/top-up", status_code=201)
def top_up_daily_cash(
    session_id: UUID,
    payload: DailyCashFloatTopUp,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_tenant_roles(context, {UserRole.COMPANY_OWNER, UserRole.COMPANY_OWNER_COPY, UserRole.BRANCH_MANAGER})
    record = db.query(CompanyOperatingRecord).filter(
        CompanyOperatingRecord.id == session_id,
        CompanyOperatingRecord.company_id == resolve_scope(context, None),
        CompanyOperatingRecord.module == "cash_control",
        CompanyOperatingRecord.record_type == "daily_cash_session",
    ).first()
    if record is None:
        raise HTTPException(status_code=404, detail="Cash session not found")
    if context.branch_id and context.role == UserRole.BRANCH_MANAGER and record.branch_id != context.branch_id:
        raise HTTPException(status_code=403, detail="This cash session belongs to another branch")
    from services.treasury_service import get_or_create_settings
    controls_active = get_or_create_settings(db, record.company_id).enforce_branch_cash_controls_enabled
    if controls_active:
        if record.branch_id is None:
            raise HTTPException(status_code=409, detail="Assign a branch before recording additional cash float")
        from database.models.treasury import BranchDailyLedger
        day = db.query(BranchDailyLedger).filter(
            BranchDailyLedger.company_id == record.company_id,
            BranchDailyLedger.branch_id == record.branch_id,
            BranchDailyLedger.business_date == date.fromisoformat(record.data["business_date"]),
        ).with_for_update().first()
        if day is None:
            raise HTTPException(status_code=409, detail="Branch treasury day must exist before adding cash float")
    # Same treasury-first lock order as cash closing and disbursements.
    record = db.query(CompanyOperatingRecord).filter(
        CompanyOperatingRecord.id == session_id,
        CompanyOperatingRecord.company_id == resolve_scope(context, None),
        CompanyOperatingRecord.module == "cash_control",
        CompanyOperatingRecord.record_type == "daily_cash_session",
    ).populate_existing().with_for_update().first()
    if record is None or record.status != "open":
        raise HTTPException(status_code=409, detail="Cash cannot be topped up after closing")
    if record.data.get("business_date") != accounting_business_date(db, record.company_id).isoformat():
        raise HTTPException(status_code=409, detail="Only today's open cash session can receive float")
    reference = payload.reference.strip().upper()
    key, _ = scope_key(record.company_id)
    journal_reference = f"cash-float:{reference}"
    if db.query(JournalEntry.id).filter(
        JournalEntry.scope_key == key,
        JournalEntry.reference_type == "daily_cash_float",
        JournalEntry.reference_id == journal_reference,
    ).first():
        raise HTTPException(status_code=409, detail="This cash float reference is already recorded")
    credit_code = {"owner_float": "3000", "bank_withdrawal": "1010", "other": "2990"}[payload.source]
    entry = post_codes(
        db, company_id=record.company_id, branch_id=record.branch_id,
        debit_code="1000", credit_code=credit_code, amount=payload.amount,
        description=f"Daily cash float | {payload.source} | {payload.reason.strip()}",
        reference_type="daily_cash_float", reference_id=journal_reference,
        user_id=context.user.id,
    )
    db.flush()
    if controls_active:
        from services.treasury_service import sync_recorded_cash_float
        sync_recorded_cash_float(
            db, company_id=record.company_id, branch_id=record.branch_id,
            business_date=date.fromisoformat(record.data["business_date"]),
            journal_id=entry.id, amount=payload.amount, user_id=context.user.id,
        )
    record.data = {**record.data, "float_topups": [
        *(record.data.get("float_topups") or []),
        {"amount": str(payload.amount), "source": payload.source,
         "reference": reference, "reason": payload.reason.strip(),
         "journal_entry_id": str(entry.id),
         "recorded_by_user_id": str(context.user.id),
         "recorded_at": datetime.now(timezone.utc).isoformat()},
    ]}
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Cash float reference already exists") from exc
    db.refresh(record)
    return _cash_session_payload(record, db)


class DailyCashClose(BaseModel):
    counted_closing: Decimal = Field(ge=0, decimal_places=2)
    note: str = Field(min_length=5, max_length=500)


def _cash_session_payload(session: CompanyOperatingRecord, db: Session) -> dict:
    cash_data = dict(session.data or {})
    opening = Decimal(str(cash_data.get("counted_opening", "0")))
    opening_at = datetime.fromisoformat(cash_data["opened_at"])
    # Include posted, actual cash-ledger movement only; never infer cash from
    # principal totals, promises to pay, or unposted journals.
    rows = (
        db.query(JournalLine.debit, JournalLine.credit)
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .join(AccountingAccount, AccountingAccount.id == JournalLine.account_id)
        .filter(
            JournalEntry.company_id == session.company_id,
            JournalEntry.branch_id == session.branch_id if session.branch_id else JournalEntry.branch_id.is_(None),
            JournalEntry.entry_date == date.fromisoformat(cash_data["business_date"]),
            JournalEntry.status == "posted",
            JournalEntry.posted_at >= opening_at,
            AccountingAccount.code == "1000",
        )
        .all()
    )
    movement = sum((Decimal(str(debit)) - Decimal(str(credit)) for debit, credit in rows), Decimal("0"))
    expected = opening + movement
    counted = cash_data.get("counted_closing")
    if session.status == "closed" and cash_data.get("expected_closing_at_confirmation") is not None:
        expected = Decimal(str(cash_data["expected_closing_at_confirmation"]))
        movement = Decimal(str(cash_data.get("cash_movement_at_confirmation", movement)))
    return {
        "id": str(session.id), "branch_id": str(session.branch_id) if session.branch_id else None,
        "business_date": cash_data["business_date"], "status": session.status,
        "counted_opening": str(opening), "cash_movement": str(movement),
        "float_topups": cash_data.get("float_topups", []),
        "expected_closing": str(expected),
        "counted_closing": counted,
        "variance": str(Decimal(str(counted)) - expected) if counted is not None else None,
        "opened_by_user_id": cash_data.get("opened_by_user_id"),
        "opened_at": cash_data.get("opened_at"),
        "closed_by_user_id": cash_data.get("closed_by_user_id"),
        "closed_at": cash_data.get("closed_at"),
        "note": cash_data.get("note"),
        "closing_note": cash_data.get("closing_note"),
        "coverage_note": "Reconciles only posted cash-account (1000) journal lines recorded after opening for this branch and date. Unposted, unassigned or missing cash movements must be reconciled separately.",
    }


class LegacyFolioReceiptCreate(BaseModel):
    folio_number: str = Field(min_length=2, max_length=80)
    client_name: str = Field(min_length=3, max_length=180)
    amount: Decimal = Field(gt=0, decimal_places=2)
    payment_channel: str = Field(default="cash", pattern="^(cash|bank|electronic)$")
    receipt_reference: str = Field(min_length=4, max_length=120)
    branch_id: UUID | None = None


@router.post("/legacy-folio-receipts", status_code=201)
def record_legacy_folio_receipt(
    payload: LegacyFolioReceiptCreate,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    if not context.is_platform_admin:
        require_tenant_roles(context, CASHIER_ROLES)
    company_id = resolve_scope(context, None)
    branch = resolve_branch_scope(db, context, company_id, payload.branch_id)
    folio = payload.folio_number.strip().upper()
    receipt = payload.receipt_reference.strip().upper()
    if len(folio) < 2 or len(receipt) < 4 or len(payload.client_name.strip()) < 3:
        raise HTTPException(status_code=422, detail="Provide a valid folio, client name and unique receipt reference")
    # Receipt references are unique across the company; repeated form submits
    # must not post the same money twice. Folio numbers themselves can recur.
    key, _ = scope_key(company_id)
    if db.query(JournalEntry.id).filter(
        JournalEntry.scope_key == key,
        JournalEntry.reference_type == "legacy_folio_receipt",
        JournalEntry.reference_id == receipt,
    ).first():
        raise HTTPException(status_code=409, detail="This legacy receipt reference has already been recorded")
    account = {"cash": "1000", "bank": "1010", "electronic": "1020"}[payload.payment_channel]
    entry = post_codes(
        db, company_id=company_id, branch_id=branch,
        debit_code=account, credit_code="2990", amount=payload.amount,
        description=f"Legacy folio {folio} | {payload.client_name.strip()} | {payload.payment_channel} | pending reconciliation",
        reference_type="legacy_folio_receipt", reference_id=receipt,
        user_id=context.user.id,
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Duplicate legacy receipt reference") from exc
    result = entry_query(db, key).filter(JournalEntry.id == entry.id).first()
    return {
        "id": str(result.id), "receipt_reference": receipt,
        "folio_number": folio, "client_name": payload.client_name.strip(),
        "amount": str(payload.amount), "payment_channel": payload.payment_channel,
        "entry_date": result.entry_date.isoformat(), "status": "pending_reconciliation",
        "journal_entry_id": str(result.id),
    }


@router.get("/legacy-folio-receipts")
def list_legacy_folio_receipts(
    from_date: date | None = None,
    to_date: date | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    if not context.is_platform_admin:
        require_tenant_roles(context, CASHIER_ROLES | {UserRole.AUDITOR, UserRole.COMPLIANCE_OFFICER})
    company_id = resolve_scope(context, None)
    branch = resolve_branch_scope(db, context, company_id, branch_id)
    key, _ = scope_key(company_id)
    query = db.query(JournalEntry).filter(
        JournalEntry.scope_key == key,
        JournalEntry.reference_type == "legacy_folio_receipt",
        JournalEntry.status == "posted",
    )
    if branch is not None:
        query = query.filter(JournalEntry.branch_id == branch)
    if from_date:
        query = query.filter(JournalEntry.entry_date >= from_date)
    if to_date:
        query = query.filter(JournalEntry.entry_date <= to_date)
    rows = query.order_by(JournalEntry.entry_date.desc(), JournalEntry.created_at.desc()).limit(500).all()
    return [{"id": str(row.id), "receipt_reference": row.reference_id,
             "description": row.description, "amount": str(row.total_debit),
             "entry_date": row.entry_date.isoformat(), "status": "pending_reconciliation"}
            for row in rows]


@router.get("/daily-cash")
def get_daily_cash_session(
    business_date: date,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    if not context.is_platform_admin:
        require_tenant_roles(context, CASHIER_ROLES | {UserRole.AUDITOR, UserRole.COMPLIANCE_OFFICER})
    company_id = resolve_scope(context, None)
    selected_branch = resolve_branch_scope(db, context, company_id, branch_id)
    ref = f"cash-day:{selected_branch or 'company'}:{business_date.isoformat()}"
    record = db.query(CompanyOperatingRecord).filter(
        CompanyOperatingRecord.company_id == company_id,
        CompanyOperatingRecord.module == "cash_control",
        CompanyOperatingRecord.record_type == "daily_cash_session",
        CompanyOperatingRecord.reference == ref,
    ).first()
    return _cash_session_payload(record, db) if record else None


@router.post("/daily-cash/open", status_code=201)
def open_daily_cash_session(
    payload: DailyCashOpen,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    if not context.is_platform_admin:
        require_tenant_roles(context, CASHIER_ROLES)
    company_id = resolve_scope(context, None)
    branch = resolve_branch_scope(db, context, company_id, payload.branch_id)
    if payload.business_date != accounting_business_date(db, company_id):
        raise HTTPException(status_code=422, detail="Cash sessions may only be opened for today's business date")
    ref = f"cash-day:{branch or 'company'}:{payload.business_date.isoformat()}"
    now = datetime.now(timezone.utc)
    record = CompanyOperatingRecord(
        company_id=company_id, branch_id=branch, module="cash_control",
        record_type="daily_cash_session", reference=ref,
        title=f"Cash session {payload.business_date.isoformat()}", status="open",
        created_by_user_id=context.user.id, currency="LSL",
        data={
            "business_date": payload.business_date.isoformat(),
            "counted_opening": str(payload.counted_opening),
            "opened_by_user_id": str(context.user.id),
            "opened_at": now.isoformat(),
            "note": payload.note,
        },
    )
    from services.treasury_service import get_or_create_settings
    cash_controls_active = get_or_create_settings(db, company_id).enforce_branch_cash_controls_enabled
    if branch is None and cash_controls_active:
        raise HTTPException(status_code=409, detail="Select an active branch before opening the daily cash session")
    db.add(record)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="A cash session already exists for this branch and date") from exc
    if cash_controls_active:
        from services.treasury_service import sync_counted_cash_opening
        sync_counted_cash_opening(
            db, company_id=company_id, branch_id=branch,
            business_date=payload.business_date, session_id=record.id,
            amount=payload.counted_opening, user_id=context.user.id,
        )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="A cash session already exists for this branch and date") from exc
    db.refresh(record)
    return _cash_session_payload(record, db)


@router.post("/daily-cash/{session_id}/close")
def close_daily_cash_session(
    session_id: UUID,
    payload: DailyCashClose,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    if not context.is_platform_admin:
        require_tenant_roles(context, CASHIER_ROLES)
    record = db.query(CompanyOperatingRecord).filter(
        CompanyOperatingRecord.id == session_id,
        CompanyOperatingRecord.company_id == resolve_scope(context, None),
        CompanyOperatingRecord.module == "cash_control",
        CompanyOperatingRecord.record_type == "daily_cash_session",
    ).first()
    if record is None:
        raise HTTPException(status_code=404, detail="Cash session not found")
    if context.branch_id and context.role not in COMPANY_MANAGEMENT_ROLES and record.branch_id != context.branch_id:
        raise HTTPException(status_code=403, detail="Cash sessions in another branch are not accessible")
    resolve_branch_scope(db, context, record.company_id, record.branch_id)
    if record.status != "open":
        raise HTTPException(status_code=409, detail="The cash day has already been closed")
    from services.treasury_service import get_or_create_settings
    controls_active = get_or_create_settings(db, record.company_id).enforce_branch_cash_controls_enabled
    if controls_active:
        # Cash outflows and closing lock the same branch-day row first.
        from database.models.treasury import BranchDailyLedger
        day = db.query(BranchDailyLedger).filter(
            BranchDailyLedger.company_id == record.company_id,
            BranchDailyLedger.branch_id == record.branch_id,
            BranchDailyLedger.business_date == date.fromisoformat(record.data["business_date"]),
        ).with_for_update().first()
        if day is None:
            raise HTTPException(status_code=409, detail="Branch treasury day must exist before closing cash")
    record = db.query(CompanyOperatingRecord).filter(
        CompanyOperatingRecord.id == session_id,
        CompanyOperatingRecord.company_id == resolve_scope(context, None),
        CompanyOperatingRecord.module == "cash_control",
        CompanyOperatingRecord.record_type == "daily_cash_session",
    ).populate_existing().with_for_update().first()
    if record is None or record.status != "open":
        raise HTTPException(status_code=409, detail="The cash day has already been closed or removed")
    before = _cash_session_payload(record, db)
    now = datetime.now(timezone.utc)
    record.status = "closed"
    record.data = {**(record.data or {}),
                   "counted_closing": str(payload.counted_closing),
                   "expected_closing_at_confirmation": before["expected_closing"],
                   "cash_movement_at_confirmation": before["cash_movement"],
                   "variance_at_confirmation": str(payload.counted_closing - Decimal(before["expected_closing"])),
                   "closing_note": payload.note.strip(),
                   "closed_by_user_id": str(context.user.id),
                   "closed_at": now.isoformat()}
    db.commit()
    db.refresh(record)
    return _cash_session_payload(record, db)


READ_ROLES = FINANCE_ROLES | {UserRole.AUDITOR, UserRole.COMPLIANCE_OFFICER}


def resolve_scope(context: TenantContext, company_id: UUID | None):
    if context.is_platform_admin:
        return company_id
    if not context.company_id:
        raise HTTPException(status_code=403, detail="Company accounting access is required")
    return context.company_id


def require_read(context: TenantContext):
    if not context.is_platform_admin:
        require_tenant_roles(context, READ_ROLES)


def require_write(context: TenantContext):
    if not context.is_platform_admin:
        require_tenant_roles(context, FINANCE_ROLES)


def resolve_branch_scope(db: Session, context: TenantContext, company_id: UUID | None, branch_id: UUID | None):
    if context.is_platform_admin:
        selected = branch_id
    elif context.branch_id and context.role not in COMPANY_MANAGEMENT_ROLES:
        selected = context.branch_id
    else:
        selected = branch_id
    if selected and company_id:
        branch = db.get(CompanyBranch, selected)
        if not branch or branch.company_id != company_id:
            raise HTTPException(status_code=404, detail="Branch was not found in the active company")
    return selected


@router.post("/bootstrap", response_model=list[AccountingAccountRead])
def bootstrap_chart(
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    rows = ensure_chart(db, company_id=selected_company_id)
    db.commit()
    return rows


@router.get("/accounts", response_model=list[AccountingAccountRead])
def list_accounts(
    company_id: UUID | None = None,
    include_inactive: bool = False,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    key, _ = scope_key(selected_company_id)
    ensure_chart(db, company_id=selected_company_id)
    db.commit()
    query = db.query(AccountingAccount).filter(AccountingAccount.scope_key == key)
    if not include_inactive:
        query = query.filter(AccountingAccount.is_active.is_(True))
    return query.order_by(AccountingAccount.code.asc()).all()


@router.post("/accounts", response_model=AccountingAccountRead, status_code=status.HTTP_201_CREATED)
def create_account(
    payload: AccountingAccountCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    key, scope_type = scope_key(selected_company_id)
    account = AccountingAccount(
        scope_key=key,
        scope_type=scope_type,
        company_id=selected_company_id,
        branch_id=payload.branch_id,
        parent_id=payload.parent_id,
        code=payload.code.strip().upper(),
        name=payload.name.strip(),
        account_type=payload.account_type,
        normal_balance=payload.normal_balance,
        description=payload.description,
        is_system=False,
        is_active=True,
    )
    db.add(account)
    try:
        db.commit()
        db.refresh(account)
        return account
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="This account code already exists") from error


@router.patch("/accounts/{account_id}", response_model=AccountingAccountRead)
def update_account(
    account_id: UUID,
    payload: AccountingAccountUpdate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    key, _ = scope_key(selected_company_id)
    account = db.query(AccountingAccount).filter(
        AccountingAccount.id == account_id,
        AccountingAccount.scope_key == key,
    ).first()
    if not account:
        raise HTTPException(status_code=404, detail="Accounting account not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(account, field, value)
    db.commit()
    db.refresh(account)
    return account


@router.get("/journal-entries", response_model=list[JournalEntryRead])
def list_entries(
    company_id: UUID | None = None,
    status_filter: str | None = Query(None, alias="status"),
    from_date: date | None = None,
    to_date: date | None = None,
    branch_id: UUID | None = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    if not context.is_platform_admin:
        require_tenant_roles(context, READ_ROLES | CASHIER_ROLES)
    selected_company_id = resolve_scope(context, company_id)
    key, _ = scope_key(selected_company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    query = entry_query(db, key)
    if selected_branch_id:
        query = query.filter(JournalEntry.branch_id == selected_branch_id)
    if status_filter:
        query = query.filter(JournalEntry.status == status_filter)
    if from_date:
        query = query.filter(JournalEntry.entry_date >= from_date)
    if to_date:
        query = query.filter(JournalEntry.entry_date <= to_date)
    return query.order_by(JournalEntry.entry_date.desc(), JournalEntry.created_at.desc()).offset(skip).limit(limit).all()


@router.post("/opening-balances", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def create_opening_balance_migration(
    payload: OpeningBalanceMigrationCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    """Create a balanced opening-balance migration as a draft journal.

    The normal maker/checker posting endpoint remains responsible for turning
    this draft into official ledger truth.
    """
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company for opening balances")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    key, _ = scope_key(selected_company_id)
    ensure_chart(db, company_id=selected_company_id)

    prior_posting = db.query(JournalEntry.id).filter(
        JournalEntry.scope_key == key,
        JournalEntry.status == "posted",
        JournalEntry.entry_date < payload.entry_date,
    )
    if selected_branch_id:
        prior_posting = prior_posting.filter(JournalEntry.branch_id == selected_branch_id)
    if prior_posting.first():
        raise HTTPException(
            status_code=409,
            detail="Opening balances cannot be dated after earlier posted accounting activity",
        )

    duplicate = db.query(JournalEntry.id).filter(
        JournalEntry.scope_key == key,
        JournalEntry.reference_type == "opening_balance_migration",
        JournalEntry.reference_id == payload.migration_reference,
    ).first()
    if duplicate:
        raise HTTPException(status_code=409, detail="That opening-balance migration reference already exists")

    entry = create_entry(
        db,
        company_id=selected_company_id,
        branch_id=selected_branch_id,
        created_by_user_id=context.user.id,
        entry_date=payload.entry_date,
        description=payload.description,
        reference_type="opening_balance_migration",
        reference_id=payload.migration_reference,
        status_value="draft",
        lines=[item.model_dump() for item in payload.lines],
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.post("/journal-entries", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def add_entry(
    payload: JournalEntryCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    entry = create_entry(
        db,
        company_id=selected_company_id,
        branch_id=selected_branch_id,
        created_by_user_id=context.user.id,
        entry_date=payload.entry_date,
        description=payload.description,
        reference_type=payload.reference_type,
        reference_id=payload.reference_id,
        lines=[item.model_dump() for item in payload.lines],
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.post("/journal-entries/{entry_id}/post", response_model=JournalEntryRead)
def post_entry(
    entry_id: UUID,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    key, _ = scope_key(selected_company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, None)
    query = entry_query(db, key).filter(JournalEntry.id == entry_id)
    if selected_branch_id:
        query = query.filter(JournalEntry.branch_id == selected_branch_id)
    entry = query.first()
    if not entry:
        raise HTTPException(status_code=404, detail="Journal entry not found")
    if entry.status != "draft":
        raise HTTPException(status_code=409, detail="Only draft entries can be posted")
    if entry.created_by_user_id == context.user.id:
        raise HTTPException(status_code=409, detail="Maker/checker control: the journal creator cannot post it")

    from services.governance_control_service import ensure_accounting_period_open
    ensure_accounting_period_open(db, company_id=selected_company_id, entry_date=entry.entry_date)
    validate_postable_entry(db, entry)
    entry.status = "posted"
    entry.posted_by_user_id = context.user.id
    entry.posted_at = datetime.now(timezone.utc)
    db.commit()
    return entry_query(db, key).filter(JournalEntry.id == entry.id).first()


@router.post("/expenses", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def record_expense(
    payload: ExpensePostCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    """Replacement for the old expense module: expenses are accounting entries."""
    if not context.is_platform_admin:
        require_tenant_roles(context, CASHIER_ROLES)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company for company expenses")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    reference = payload.external_reference or str(uuid4())
    if payload.paid_now and selected_branch_id is None:
        raise HTTPException(status_code=409, detail="Select a branch before recording a cash expense")
    entry = post_expense(
        db,
        company_id=selected_company_id,
        branch_id=selected_branch_id,
        amount=payload.amount,
        expense_account_code=payload.expense_account_code,
        description=payload.description,
        reference_id=reference,
        user_id=context.user.id,
        paid_now=payload.paid_now,
        entry_date=payload.entry_date,
    )
    if payload.paid_now:
        from services.treasury_service import sync_paid_accounting_expense
        sync_paid_accounting_expense(
            db, company_id=selected_company_id, branch_id=selected_branch_id,
            business_date=payload.entry_date or accounting_business_date(db, selected_company_id),
            journal_id=entry.id, amount=payload.amount,
            description=payload.description, user_id=context.user.id,
        )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


def trial_balance_data(
    db: Session,
    key: str,
    from_date=None,
    to_date=None,
    branch_id: UUID | None = None,
    exclude_reference_types: set[str] | None = None,
):
    query = db.query(
        AccountingAccount.id,
        AccountingAccount.code,
        AccountingAccount.name,
        AccountingAccount.account_type,
        AccountingAccount.normal_balance,
        func.coalesce(func.sum(JournalLine.debit), 0),
        func.coalesce(func.sum(JournalLine.credit), 0),
    ).outerjoin(JournalLine, JournalLine.account_id == AccountingAccount.id).outerjoin(
        JournalEntry, JournalEntry.id == JournalLine.journal_entry_id
    ).filter(AccountingAccount.scope_key == key)

    # Keep empty chart accounts visible; filters on JournalEntry therefore need
    # to tolerate NULL rows from the outer join.
    query = query.filter((JournalEntry.id.is_(None)) | (JournalEntry.status == "posted"))
    if from_date:
        query = query.filter((JournalEntry.id.is_(None)) | (JournalEntry.entry_date >= from_date))
    if to_date:
        query = query.filter((JournalEntry.id.is_(None)) | (JournalEntry.entry_date <= to_date))
    if branch_id:
        query = query.filter((JournalEntry.id.is_(None)) | (JournalEntry.branch_id == branch_id))
    if exclude_reference_types:
        query = query.filter(
            (JournalEntry.id.is_(None))
            | (JournalEntry.reference_type.is_(None))
            | (~JournalEntry.reference_type.in_(exclude_reference_types))
        )

    rows = query.group_by(
        AccountingAccount.id,
        AccountingAccount.code,
        AccountingAccount.name,
        AccountingAccount.account_type,
        AccountingAccount.normal_balance,
    ).order_by(AccountingAccount.code).all()

    lines = []
    for account_id, code, name, account_type, normal_balance, debit, credit in rows:
        debit, credit = Decimal(debit), Decimal(credit)
        # Trial-balance balances stay on the conventional debit-minus-credit basis.
        # Statement presentation converts credit-balance classes later. This preserves
        # contra-assets (e.g. accumulated depreciation) as negative assets instead of
        # incorrectly adding them to gross assets.
        balance = debit - credit
        lines.append(TrialBalanceLine(
            account_id=account_id,
            code=code,
            name=name,
            account_type=account_type,
            debit=debit,
            credit=credit,
            balance=balance,
        ))
    return lines


def _ledger_book_data(
    db: Session,
    *,
    key: str,
    account: AccountingAccount,
    from_date: date,
    to_date: date,
    branch_id: UUID | None,
    include_detail: bool,
) -> dict:
    opening_q = db.query(
        func.coalesce(func.sum(JournalLine.debit), 0),
        func.coalesce(func.sum(JournalLine.credit), 0),
    ).join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id).filter(
        JournalLine.account_id == account.id,
        JournalEntry.scope_key == key,
        JournalEntry.status == "posted",
        JournalEntry.entry_date < from_date,
    )
    if branch_id:
        opening_q = opening_q.filter(JournalEntry.branch_id == branch_id)
    opening_debit, opening_credit = opening_q.first()
    opening = Decimal(opening_debit) - Decimal(opening_credit)
    if account.normal_balance == "credit":
        opening = -opening

    running = opening
    rows = []
    debit_total = Decimal("0.00")
    credit_total = Decimal("0.00")
    for journal_line, entry in ledger_rows(
        db,
        key,
        account.id,
        from_date=from_date,
        to_date=to_date,
        branch_id=branch_id,
    ):
        debit = Decimal(journal_line.debit)
        credit = Decimal(journal_line.credit)
        debit_total += debit
        credit_total += credit
        movement = debit - credit
        if account.normal_balance == "credit":
            movement = -movement
        running += movement
        if include_detail:
            rows.append({
                "entry_id": str(entry.id),
                "entry_number": entry.entry_number,
                "entry_date": entry.entry_date.isoformat(),
                "description": journal_line.description or entry.description,
                "reference_type": entry.reference_type,
                "reference_id": entry.reference_id,
                "debit": debit,
                "credit": credit,
                "running_balance": running,
            })

    return {
        "account_id": str(account.id),
        "account_code": account.code,
        "account_name": account.name,
        "account_type": account.account_type,
        "normal_balance": account.normal_balance,
        "opening_balance": opening,
        "period_debit": debit_total,
        "period_credit": credit_total,
        "closing_balance": running,
        "lines": rows,
    }


def _ledger_book_summary_data(
    db: Session,
    *,
    key: str,
    accounts: list[AccountingAccount],
    from_date: date,
    to_date: date,
    branch_id: UUID | None,
) -> list[dict]:
    """Build ledger account summaries with two grouped queries instead of N+1 account scans."""
    account_ids = [account.id for account in accounts]
    if not account_ids:
        return []

    opening_q = db.query(
        JournalLine.account_id,
        func.coalesce(func.sum(JournalLine.debit), 0).label("debit"),
        func.coalesce(func.sum(JournalLine.credit), 0).label("credit"),
    ).join(
        JournalEntry, JournalEntry.id == JournalLine.journal_entry_id
    ).filter(
        JournalLine.account_id.in_(account_ids),
        JournalEntry.scope_key == key,
        JournalEntry.status == "posted",
        JournalEntry.entry_date < from_date,
    )
    if branch_id:
        opening_q = opening_q.filter(JournalEntry.branch_id == branch_id)
    opening_rows = {
        account_id: (Decimal(debit), Decimal(credit))
        for account_id, debit, credit in opening_q.group_by(JournalLine.account_id).all()
    }

    period_q = db.query(
        JournalLine.account_id,
        func.coalesce(func.sum(JournalLine.debit), 0).label("debit"),
        func.coalesce(func.sum(JournalLine.credit), 0).label("credit"),
    ).join(
        JournalEntry, JournalEntry.id == JournalLine.journal_entry_id
    ).filter(
        JournalLine.account_id.in_(account_ids),
        JournalEntry.scope_key == key,
        JournalEntry.status == "posted",
        JournalEntry.entry_date.between(from_date, to_date),
    )
    if branch_id:
        period_q = period_q.filter(JournalEntry.branch_id == branch_id)
    period_rows = {
        account_id: (Decimal(debit), Decimal(credit))
        for account_id, debit, credit in period_q.group_by(JournalLine.account_id).all()
    }

    summaries: list[dict] = []
    for account in accounts:
        opening_debit, opening_credit = opening_rows.get(
            account.id, (Decimal("0.00"), Decimal("0.00"))
        )
        period_debit, period_credit = period_rows.get(
            account.id, (Decimal("0.00"), Decimal("0.00"))
        )

        opening = opening_debit - opening_credit
        movement = period_debit - period_credit
        if account.normal_balance == "credit":
            opening = -opening
            movement = -movement

        summaries.append({
            "account_id": str(account.id),
            "account_code": account.code,
            "account_name": account.name,
            "account_type": account.account_type,
            "normal_balance": account.normal_balance,
            "opening_balance": opening,
            "period_debit": period_debit,
            "period_credit": period_credit,
            "closing_balance": opening + movement,
            "lines": [],
        })
    return summaries


def financial_books_pack_data(
    db: Session,
    *,
    company_id,
    from_date: date,
    to_date: date,
    branch_id: UUID | None,
    include_ledger_detail: bool = True,
) -> dict:
    """Assemble LoanHub's Frank Wood-aligned books for one accounting period."""
    if from_date > to_date:
        raise HTTPException(status_code=422, detail="from_date must not be after to_date")

    ensure_chart(db, company_id=company_id)
    key, _ = scope_key(company_id)

    trial_lines = trial_balance_data(db, key, from_date, to_date, branch_id)
    trial = {
        "from_date": from_date.isoformat(),
        "to_date": to_date.isoformat(),
        "total_debit": sum((line.debit for line in trial_lines), Decimal("0.00")),
        "total_credit": sum((line.credit for line in trial_lines), Decimal("0.00")),
        "difference": (
            sum((line.debit for line in trial_lines), Decimal("0.00"))
            - sum((line.credit for line in trial_lines), Decimal("0.00"))
        ),
        "lines": [
            {
                "account_id": str(line.account_id),
                "code": line.code,
                "name": line.name,
                "account_type": line.account_type,
                "debit": line.debit,
                "credit": line.credit,
                "balance": line.balance,
            }
            for line in trial_lines
        ],
    }

    accounts = db.query(AccountingAccount).filter(
        AccountingAccount.scope_key == key,
        AccountingAccount.is_active.is_(True),
    ).order_by(AccountingAccount.code.asc()).all()
    if include_ledger_detail:
        general_ledger = [
            _ledger_book_data(
                db,
                key=key,
                account=account,
                from_date=from_date,
                to_date=to_date,
                branch_id=branch_id,
                include_detail=True,
            )
            for account in accounts
        ]
    else:
        general_ledger = _ledger_book_summary_data(
            db,
            key=key,
            accounts=accounts,
            from_date=from_date,
            to_date=to_date,
            branch_id=branch_id,
        )

    income = statement(
        db,
        key=key,
        statement_name="income_statement",
        account_types={"revenue", "expense"},
        from_date=from_date,
        to_date=to_date,
        branch_id=branch_id,
    )
    position = statement(
        db,
        key=key,
        statement_name="statement_of_financial_position",
        account_types={"asset", "liability", "equity"},
        from_date=None,
        to_date=to_date,
        branch_id=branch_id,
    )

    return {
        "reconciliation": reconcile_books_pack({"trial_balance": trial, "general_ledger": general_ledger}),
        "book_pack": "LoanHub Financial Books",
        "accounting_basis": "Frank Wood-aligned double-entry financial accounting",
        "company_id": str(company_id) if company_id else None,
        "branch_id": str(branch_id) if branch_id else None,
        "period": {
            "from_date": from_date.isoformat(),
            "to_date": to_date.isoformat(),
        },
        "book_index": [
            {"order": 1, "book": "books_of_original_entry", "purpose": "source transaction recording and folio traceability"},
            {"order": 2, "book": "general_ledger", "purpose": "account-by-account double-entry record"},
            {"order": 3, "book": "trial_balance", "purpose": "debit/credit arithmetical control"},
            {"order": 4, "book": "income_statement", "purpose": "period financial performance"},
            {"order": 5, "book": "statement_of_financial_position", "purpose": "assets, liabilities and equity at period end"},
            {"order": 6, "book": "statement_of_changes_in_equity", "purpose": "movement in company equity"},
            {"order": 7, "book": "statement_of_cash_flows", "purpose": "operating, investing and financing cash flows"},
            {"order": 8, "book": "receipts_and_payments", "purpose": "cash-book summary"},
            {"order": 9, "book": "financial_ratios", "purpose": "profitability, liquidity, efficiency and capital analysis"},
            {"order": 10, "book": "accounting_controls", "purpose": "integrity, completeness, reconciliation and governance"},
        ],
        "books_of_original_entry": books_of_original_entry(
            db,
            company_id=company_id,
            from_date=from_date,
            to_date=to_date,
            branch_id=branch_id,
        ),
        "source_book_traceability": source_book_traceability(
            db,
            company_id=company_id,
            from_date=from_date,
            to_date=to_date,
            branch_id=branch_id,
        ),
        "general_ledger": general_ledger,
        "trial_balance": trial,
        "income_statement": income.model_dump(),
        "statement_of_financial_position": position.model_dump(),
        "statement_of_changes_in_equity": statement_of_changes_in_equity_data(
            db,
            company_id=company_id,
            from_date=from_date,
            to_date=to_date,
            branch_id=branch_id,
        ),
        "statement_of_cash_flows": cash_flow_statement(
            db,
            company_id=company_id,
            from_date=from_date,
            to_date=to_date,
            branch_id=branch_id,
        ),
        "receipts_and_payments": receipts_and_payments_summary(
            db,
            company_id=company_id,
            from_date=from_date,
            to_date=to_date,
            branch_id=branch_id,
        ),
        "financial_ratios": financial_ratio_analysis(
            db,
            company_id=company_id,
            from_date=from_date,
            to_date=to_date,
            branch_id=branch_id,
        ),
        "accounting_controls": {
            "error_diagnostics": accounting_error_diagnostics(
                db,
                company_id=company_id,
                from_date=from_date,
                to_date=to_date,
                branch_id=branch_id,
            ),
            "incomplete_records": incomplete_records_control(
                db,
                company_id=company_id,
                from_date=from_date,
                to_date=to_date,
                branch_id=branch_id,
            ),
            "modern_practice_readiness": accounting_modern_practice_readiness(
                db,
                company_id=company_id,
                from_date=from_date,
                to_date=to_date,
                branch_id=branch_id,
            ),
        },
        "preparation_note": (
            "This pack is generated from posted LoanHub ledger data. Draft journals are excluded. "
            "It is an accounting book pack, not a substitute for jurisdiction-specific statutory filing."
        ),
    }


@router.get("/financial-books")
def financial_books(
    company_id: UUID | None = None,
    from_date: date = Query(...),
    to_date: date = Query(...),
    branch_id: UUID | None = None,
    include_ledger_detail: bool = Query(default=True),
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company for financial books")
    selected_branch_id = resolve_branch_scope(
        db, context, selected_company_id, branch_id
    )
    return financial_books_pack_data(
        db,
        company_id=selected_company_id,
        from_date=from_date,
        to_date=to_date,
        branch_id=selected_branch_id,
        include_ledger_detail=include_ledger_detail,
    )


@router.get("/financial-books/latest")
def latest_prepared_financial_books(
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    """Return the newest automatically prepared company-wide Financial Books snapshot."""
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company for financial books")

    selected_branch_id = resolve_branch_scope(
        db, context, selected_company_id, branch_id
    )
    query = db.query(CompanyOperatingRecord).filter(
        CompanyOperatingRecord.company_id == selected_company_id,
        CompanyOperatingRecord.module == "accounting",
        CompanyOperatingRecord.record_type == "financial_books_daily_snapshot",
        CompanyOperatingRecord.is_archived.is_(False),
    )
    if selected_branch_id is None:
        query = query.filter(CompanyOperatingRecord.branch_id.is_(None))
    else:
        query = query.filter(CompanyOperatingRecord.branch_id == selected_branch_id)
    row = query.order_by(CompanyOperatingRecord.reference.desc()).first()
    if row is None:
        return {"available": False, "books": None}

    payload = dict(row.data or {})
    return {
        "available": True,
        "reference": row.reference,
        "prepared_at": payload.get("prepared_at"),
        "timezone": payload.get("timezone") or "Africa/Maseru",
        "schedule": payload.get("schedule") or "03:30",
        "from_date": payload.get("from_date"),
        "to_date": payload.get("to_date"),
        "branch_id": payload.get("branch_id"),
        "scope_name": payload.get("scope_name"),
        "books": payload.get("pack"),
    }


@router.get("/month-end-control-pack")
def get_month_end_control_pack(
    company_id: UUID | None = None,
    period_start: date = Query(...),
    period_end: date = Query(...),
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company for month-end controls")
    selected_branch_id = resolve_branch_scope(
        db, context, selected_company_id, branch_id
    )
    return month_end_control_pack(
        db,
        company_id=selected_company_id,
        period_start=period_start,
        period_end=period_end,
        branch_id=selected_branch_id,
    )


@router.post("/month-end-adjustments/drafts", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def create_month_end_adjustment_draft(
    payload: MonthEndAdjustmentDraftCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company for month-end adjustments")
    selected_branch_id = resolve_branch_scope(
        db, context, selected_company_id, payload.branch_id
    )
    entry = prepare_month_end_adjustment_draft(
        db,
        company_id=selected_company_id,
        branch_id=selected_branch_id,
        adjustment_type=payload.adjustment_type,
        amount=payload.amount,
        account_code=payload.account_code,
        description=payload.description,
        reference_id=payload.reference_id or str(uuid4()),
        entry_date=payload.entry_date,
        reversal_date=payload.reversal_date,
        user_id=context.user.id,
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.post("/month-end-adjustments/prepare-reversals")
def prepare_month_end_reversal_drafts(
    as_of: date = Query(...),
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company for month-end reversals")
    selected_branch_id = resolve_branch_scope(
        db, context, selected_company_id, branch_id
    )
    result = prepare_due_adjustment_reversal_drafts(
        db,
        company_id=selected_company_id,
        as_of=as_of,
        branch_id=selected_branch_id,
        user_id=context.user.id,
    )
    db.commit()
    return result


@router.get("/treasury/commitments")
def list_treasury_commitments(
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    query = db.query(CompanyOperatingRecord).filter(
        CompanyOperatingRecord.company_id == selected_company_id,
        CompanyOperatingRecord.module == "accounting",
        CompanyOperatingRecord.record_type == "treasury_commitment",
        CompanyOperatingRecord.is_archived.is_(False),
    )
    if selected_branch_id:
        query = query.filter(CompanyOperatingRecord.branch_id == selected_branch_id)
    return [treasury_commitment_payload(row) for row in query.order_by(CompanyOperatingRecord.due_at.asc()).all()]


@router.post("/treasury/commitments", status_code=status.HTTP_201_CREATED)
def create_commitment(
    payload: TreasuryCommitmentCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    row = create_treasury_commitment(
        db,
        company_id=selected_company_id,
        branch_id=selected_branch_id,
        title=payload.title,
        category=payload.category,
        due_date=payload.due_date,
        amount=payload.amount,
        description=payload.description,
        user_id=context.user.id,
    )
    db.commit()
    db.refresh(row)
    return treasury_commitment_payload(row)


@router.post("/treasury/commitments/{commitment_id}/approve")
def approve_commitment(
    commitment_id: UUID,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, None)
    row = approve_treasury_commitment(
        db,
        company_id=selected_company_id,
        commitment_id=commitment_id,
        user_id=context.user.id,
        branch_id=selected_branch_id,
    )
    db.commit()
    db.refresh(row)
    return treasury_commitment_payload(row)


@router.post("/treasury/cash-forecast")
def cash_forecast(
    payload: TreasuryForecastRequest,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    return treasury_cash_forecast(
        db,
        company_id=selected_company_id,
        from_date=payload.from_date,
        to_date=payload.to_date,
        branch_id=selected_branch_id,
        minimum_cash=payload.minimum_cash,
        collection_rate=payload.collection_rate,
        obligation_rate=payload.obligation_rate,
        unexpected_outflow=payload.unexpected_outflow,
    )


@router.post("/treasury/stress-test")
def cash_stress_test(
    payload: TreasuryForecastRequest,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    return treasury_stress_test(
        db,
        company_id=selected_company_id,
        from_date=payload.from_date,
        to_date=payload.to_date,
        branch_id=selected_branch_id,
        minimum_cash=payload.minimum_cash,
    )


@router.get("/audit-compliance-pack")
def get_audit_compliance_pack(
    company_id: UUID | None = None,
    period_start: date = Query(...),
    period_end: date = Query(...),
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return accounting_audit_compliance_pack(
        db,
        company_id=selected_company_id,
        period_start=period_start,
        period_end=period_end,
        branch_id=selected_branch_id,
    )


@router.get("/financial-plans")
def list_financial_plans(
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    query = db.query(CompanyOperatingRecord).filter(
        CompanyOperatingRecord.company_id == selected_company_id,
        CompanyOperatingRecord.module == "accounting",
        CompanyOperatingRecord.record_type == "financial_plan",
        CompanyOperatingRecord.is_archived.is_(False),
    )
    if selected_branch_id:
        query = query.filter(CompanyOperatingRecord.branch_id == selected_branch_id)
    return [financial_plan_payload(row) for row in query.order_by(CompanyOperatingRecord.created_at.desc()).all()]


@router.post("/financial-plans", status_code=status.HTTP_201_CREATED)
def create_plan(
    payload: FinancialPlanCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    row = create_financial_plan(
        db,
        company_id=selected_company_id,
        branch_id=selected_branch_id,
        name=payload.name,
        plan_type=payload.plan_type,
        fiscal_start=payload.fiscal_start,
        fiscal_end=payload.fiscal_end,
        notes=payload.notes,
        lines=[item.model_dump() for item in payload.lines],
        user_id=context.user.id,
    )
    db.commit()
    db.refresh(row)
    return financial_plan_payload(row)


@router.post("/financial-plans/{plan_id}/approve")
def approve_plan(
    plan_id: UUID,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    row = approve_financial_plan(db, company_id=selected_company_id, plan_id=plan_id, user_id=context.user.id)
    db.commit()
    db.refresh(row)
    return financial_plan_payload(row)


@router.get("/financial-plans/{plan_id}/variance")
def plan_variance(
    plan_id: UUID,
    as_of: date = Query(...),
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    plan = db.query(CompanyOperatingRecord).filter(
        CompanyOperatingRecord.id == plan_id,
        CompanyOperatingRecord.company_id == selected_company_id,
        CompanyOperatingRecord.module == "accounting",
        CompanyOperatingRecord.record_type == "financial_plan",
        CompanyOperatingRecord.is_archived.is_(False),
    ).first()
    if not plan:
        raise HTTPException(status_code=404, detail="Financial plan not found")
    return financial_plan_variance(
        db, company_id=selected_company_id, plan=plan, as_of=as_of, branch_id=selected_branch_id
    )


@router.post("/financial-plans/{plan_id}/rolling-forecast", status_code=status.HTTP_201_CREATED)
def rolling_forecast(
    plan_id: UUID,
    cutoff_date: date = Query(...),
    name: str = Query(..., min_length=3, max_length=240),
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    plan = db.query(CompanyOperatingRecord).filter(
        CompanyOperatingRecord.id == plan_id,
        CompanyOperatingRecord.company_id == selected_company_id,
        CompanyOperatingRecord.module == "accounting",
        CompanyOperatingRecord.record_type == "financial_plan",
        CompanyOperatingRecord.is_archived.is_(False),
    ).first()
    if not plan:
        raise HTTPException(status_code=404, detail="Financial plan not found")
    row = create_rolling_forecast_from_plan(
        db,
        company_id=selected_company_id,
        source_plan=plan,
        cutoff_date=cutoff_date,
        name=name,
        user_id=context.user.id,
    )
    db.commit()
    db.refresh(row)
    return financial_plan_payload(row)


@router.get("/financial-books/export")
def export_financial_books(
    format: str = Query(..., pattern="^(pdf|xlsx)$"),
    company_id: UUID | None = None,
    from_date: date = Query(...),
    to_date: date = Query(...),
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company for financial books export")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    company = db.get(LoanCompany, selected_company_id)
    if not company:
        raise HTTPException(status_code=404, detail="Company not found")

    pack = financial_books_pack_data(
        db,
        company_id=selected_company_id,
        from_date=from_date,
        to_date=to_date,
        branch_id=selected_branch_id,
        include_ledger_detail=True,
    )
    safe_name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in company.name).strip("_") or "LoanHub"
    period_name = f"{from_date.isoformat()}_{to_date.isoformat()}"

    if format == "pdf":
        content = build_financial_books_pdf(pack, company_name=company.name)
        return Response(
            content=content,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="{safe_name}_Financial_Books_{period_name}.pdf"'
            },
        )

    content = build_financial_books_xlsx(pack, company_name=company.name)
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}_Financial_Books_{period_name}.xlsx"'
        },
    )


@router.get("/year-end-closing/preview")
def preview_year_end_closing(
    financial_year_start: date = Query(...),
    financial_year_end: date = Query(...),
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company for year-end closing")
    selected_branch_id = resolve_branch_scope(
        db, context, selected_company_id, branch_id
    )
    return year_end_closing_preview(
        db,
        company_id=selected_company_id,
        financial_year_start=financial_year_start,
        financial_year_end=financial_year_end,
        branch_id=selected_branch_id,
    )


@router.post("/year-end-closing", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def create_year_end_closing(
    financial_year_start: date = Query(...),
    financial_year_end: date = Query(...),
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company for year-end closing")
    selected_branch_id = resolve_branch_scope(
        db, context, selected_company_id, branch_id
    )
    entry = prepare_year_end_closing_draft(
        db,
        company_id=selected_company_id,
        financial_year_start=financial_year_start,
        financial_year_end=financial_year_end,
        branch_id=selected_branch_id,
        user_id=context.user.id,
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.delete("/year-end-closing/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
def cancel_year_end_closing(
    entry_id: UUID,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company for year-end closing")
    key, _ = scope_key(selected_company_id)
    entry = entry_query(db, key).filter(
        JournalEntry.id == entry_id,
        JournalEntry.reference_type == "year_end_closing",
    ).first()
    if not entry:
        raise HTTPException(status_code=404, detail="Year-end closing journal not found")
    if (
        not context.is_platform_admin
        and context.branch_id
        and context.role not in COMPANY_MANAGEMENT_ROLES
        and entry.branch_id != context.branch_id
    ):
        raise HTTPException(status_code=403, detail="Year-end draft is outside your branch scope")
    if (
        entry.created_by_user_id != context.user.id
        and not context.is_platform_admin
        and context.role not in COMPANY_MANAGEMENT_ROLES
    ):
        raise HTTPException(
            status_code=403,
            detail="Only the draft creator or company management can cancel this year-end draft",
        )
    cancel_year_end_closing_draft(
        db,
        company_id=selected_company_id,
        journal_entry_id=entry_id,
    )
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/trial-balance", response_model=TrialBalanceRead)
def trial_balance(
    company_id: UUID | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    ensure_chart(db, company_id=selected_company_id)
    db.commit()
    key, _ = scope_key(selected_company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    lines = trial_balance_data(db, key, from_date, to_date, selected_branch_id)
    return TrialBalanceRead(
        from_date=from_date,
        to_date=to_date,
        lines=lines,
        total_debit=sum((line.debit for line in lines), Decimal("0")),
        total_credit=sum((line.credit for line in lines), Decimal("0")),
    )


@router.get("/books-of-original-entry")
def original_entry_books(
    company_id: UUID | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    branch_id: UUID | None = None,
    book: str | None = Query(default=None, pattern="^(cash_book|sales_day_book|purchases_day_book|journal)$"),
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    """Trace posted accounting from source references through specialist books into the ledger."""
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return books_of_original_entry(
        db,
        company_id=selected_company_id,
        from_date=from_date,
        to_date=to_date,
        branch_id=selected_branch_id,
        book=book,
    )


@router.get("/controls/source-book-traceability")
def original_entry_traceability(
    company_id: UUID | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return source_book_traceability(
        db,
        company_id=selected_company_id,
        from_date=from_date,
        to_date=to_date,
        branch_id=selected_branch_id,
    )


@router.get("/ledger/{account_id}", response_model=LedgerRead)
def account_ledger(
    account_id: UUID,
    company_id: UUID | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    key, _ = scope_key(selected_company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    account = db.query(AccountingAccount).filter(
        AccountingAccount.id == account_id,
        AccountingAccount.scope_key == key,
    ).first()
    if not account:
        raise HTTPException(status_code=404, detail="Accounting account not found")

    opening = Decimal("0.00")
    if from_date:
        opening_q = db.query(
            func.coalesce(func.sum(JournalLine.debit), 0),
            func.coalesce(func.sum(JournalLine.credit), 0),
        ).join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id).filter(
            JournalLine.account_id == account_id,
            JournalEntry.scope_key == key,
            JournalEntry.status == "posted",
            JournalEntry.entry_date < from_date,
        )
        if selected_branch_id:
            opening_q = opening_q.filter(JournalEntry.branch_id == selected_branch_id)
        debit, credit = opening_q.first()
        opening = Decimal(debit) - Decimal(credit)
        if account.normal_balance == "credit":
            opening = -opening

    running = opening
    lines = []
    for journal_line, entry in ledger_rows(
        db, key, account_id, from_date=from_date, to_date=to_date, branch_id=selected_branch_id
    ):
        movement = Decimal(journal_line.debit) - Decimal(journal_line.credit)
        if account.normal_balance == "credit":
            movement = -movement
        running += movement
        lines.append(LedgerLineRead(
            entry_id=entry.id,
            entry_number=entry.entry_number,
            entry_date=entry.entry_date,
            description=journal_line.description or entry.description,
            reference_type=entry.reference_type,
            reference_id=entry.reference_id,
            debit=Decimal(journal_line.debit),
            credit=Decimal(journal_line.credit),
            running_balance=running,
        ))
    return LedgerRead(
        account=account,
        from_date=from_date,
        to_date=to_date,
        opening_balance=opening,
        closing_balance=running,
        lines=lines,
    )


CURRENT_ASSET_CODES = {
    "1000", "1010", "1020", "1100", "1110", "1120", "1150",
    "1200", "1210", "1220", "1300", "1400", "1600",
}
NON_CURRENT_ASSET_CODES = {"1500", "1510"}
CURRENT_LIABILITY_CODES = {"2000", "2100", "2200", "2300", "2400", "2600", "2990"}
NON_CURRENT_LIABILITY_CODES = {"2500"}


def _statement_position_class(code: str, account_type: str) -> str:
    """Classify system-chart balances for statement-of-financial-position presentation.

    User-defined accounts that are not part of the system chart remain explicitly
    unclassified instead of being silently forced into a liquidity bucket.
    """
    if account_type == "asset":
        if code in NON_CURRENT_ASSET_CODES:
            return "non_current_asset"
        if code in CURRENT_ASSET_CODES:
            return "current_asset"
        return "unclassified_asset"
    if account_type == "liability":
        if code in CURRENT_LIABILITY_CODES:
            return "current_liability"
        if code in NON_CURRENT_LIABILITY_CODES:
            return "non_current_liability"
        return "unclassified_liability"
    if account_type == "equity":
        return "equity"
    return account_type


def statement(db: Session, *, key: str, statement_name: str, account_types: set[str], from_date, to_date, branch_id=None):
    lines = trial_balance_data(
        db,
        key,
        from_date,
        to_date,
        branch_id,
        exclude_reference_types={"year_end_closing"} if statement_name == "income_statement" else None,
    )
    sections: dict[str, list[FinancialStatementLine]] = {}
    totals: dict[str, Decimal] = {}
    for line in lines:
        if line.account_type not in account_types:
            continue
        if line.account_type in {"liability", "equity", "revenue"}:
            amount = -line.balance
        else:
            amount = line.balance
        sections.setdefault(line.account_type, []).append(
            FinancialStatementLine(code=line.code, name=line.name, amount=amount)
        )
        totals[line.account_type] = totals.get(line.account_type, Decimal("0")) + amount

    if statement_name == "income_statement":
        revenue_total = totals.get("revenue", Decimal("0"))
        expense_total = totals.get("expense", Decimal("0"))
        cost_of_services = next(
            (line.amount for line in sections.get("expense", []) if line.code == "5000"),
            Decimal("0"),
        )
        totals["gross_result"] = revenue_total - cost_of_services
        totals["operating_expenses"] = expense_total - cost_of_services
        totals["net_profit"] = revenue_total - expense_total
    elif statement_name == "statement_of_financial_position":
        # Revenue and expense accounts represent profit that has increased or
        # decreased equity even before a formal year-end transfer to retained
        # earnings is posted. Present that unclosed result explicitly so the
        # statement satisfies Assets = Liabilities + Equity.
        pnl_lines = trial_balance_data(db, key, None, to_date, branch_id)
        cumulative_revenue = sum(
            (-line.balance for line in pnl_lines if line.account_type == "revenue"),
            Decimal("0"),
        )
        cumulative_expense = sum(
            (line.balance for line in pnl_lines if line.account_type == "expense"),
            Decimal("0"),
        )
        current_earnings = cumulative_revenue - cumulative_expense
        sections["current_earnings"] = [
            FinancialStatementLine(
                code="CURRENT-EARNINGS",
                name="Cumulative unclosed profit / (loss)",
                amount=current_earnings,
            )
        ]
        totals["current_earnings"] = current_earnings
        totals["total_equity"] = totals.get("equity", Decimal("0")) + current_earnings

        position_totals = {
            "non_current_assets": Decimal("0"),
            "current_assets": Decimal("0"),
            "unclassified_assets": Decimal("0"),
            "current_liabilities": Decimal("0"),
            "non_current_liabilities": Decimal("0"),
            "unclassified_liabilities": Decimal("0"),
        }
        for line in lines:
            presented_amount = (
                -line.balance
                if line.account_type in {"liability", "equity", "revenue"}
                else line.balance
            )
            position_class = _statement_position_class(line.code, line.account_type)
            key_name = {
                "non_current_asset": "non_current_assets",
                "current_asset": "current_assets",
                "unclassified_asset": "unclassified_assets",
                "current_liability": "current_liabilities",
                "non_current_liability": "non_current_liabilities",
                "unclassified_liability": "unclassified_liabilities",
            }.get(position_class)
            if key_name:
                position_totals[key_name] += presented_amount

        totals.update(position_totals)
        totals["working_capital"] = (
            totals["current_assets"] - totals["current_liabilities"]
        )
        totals["total_assets"] = totals.get("asset", Decimal("0"))
        totals["total_liabilities"] = totals.get("liability", Decimal("0"))
        totals["net_assets"] = totals["total_assets"] - totals["total_liabilities"]
        totals["accounting_equation_difference"] = (
            totals["total_assets"]
            - totals["total_liabilities"]
            - totals["total_equity"]
        )
        # Backward-compatible alias retained for existing clients.
        totals["equity_check"] = totals["accounting_equation_difference"]
    return FinancialStatementRead(
        statement=statement_name,
        from_date=from_date,
        to_date=to_date,
        sections=sections,
        totals=totals,
    )


@router.get("/income-statement", response_model=FinancialStatementRead)
@router.get("/profit-and-loss", response_model=FinancialStatementRead, include_in_schema=False)
def income_statement(
    company_id: UUID | None = None,
    from_date: date | None = None,
    to_date: date = Query(default_factory=date.today),
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    key, _ = scope_key(selected_company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return statement(
        db, key=key, statement_name="income_statement",
        account_types={"revenue", "expense"}, from_date=from_date, to_date=to_date,
        branch_id=selected_branch_id,
    )


@router.get("/statement-of-financial-position", response_model=FinancialStatementRead)
@router.get("/balance-sheet", response_model=FinancialStatementRead, include_in_schema=False)
def statement_of_financial_position(
    company_id: UUID | None = None,
    to_date: date = Query(default_factory=date.today),
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    key, _ = scope_key(selected_company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return statement(
        db, key=key, statement_name="statement_of_financial_position",
        account_types={"asset", "liability", "equity"}, from_date=None, to_date=to_date,
        branch_id=selected_branch_id,
    )


@router.get("/dashboard", response_model=AccountingDashboardRead)
def accounting_dashboard(
    company_id: UUID | None = None,
    as_of: date = Query(default_factory=date.today),
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    key, _ = scope_key(selected_company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    lines = trial_balance_data(db, key, None, as_of, selected_branch_id)
    def presented(line):
        return -line.balance if line.account_type in {"liability", "equity", "revenue"} else line.balance

    by_code = {line.code: presented(line) for line in lines}
    totals = {}
    for line in lines:
        totals[line.account_type] = totals.get(line.account_type, Decimal("0")) + presented(line)
    total_debit = sum((line.debit for line in lines), Decimal("0"))
    total_credit = sum((line.credit for line in lines), Decimal("0"))
    revenue = totals.get("revenue", Decimal("0"))
    expenses = totals.get("expense", Decimal("0"))
    return AccountingDashboardRead(
        as_of=as_of,
        cash_and_bank=by_code.get("1000", Decimal("0")) + by_code.get("1010", Decimal("0")),
        loans_receivable=by_code.get("1100", Decimal("0")) + by_code.get("1110", Decimal("0")) + by_code.get("1120", Decimal("0")),
        total_assets=totals.get("asset", Decimal("0")),
        total_liabilities=totals.get("liability", Decimal("0")),
        equity=totals.get("equity", Decimal("0")) + (revenue - expenses),
        revenue=revenue,
        expenses=expenses,
        net_profit=revenue - expenses,
        trial_balance_difference=total_debit - total_credit,
    )


@router.get("/ratios")
def accounting_ratios(
    company_id: UUID | None = None,
    as_of: date = Query(default_factory=date.today),
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    """Basic financial-analysis ratios derived from posted ledger balances."""
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    key, _ = scope_key(selected_company_id)
    lines = trial_balance_data(db, key, None, as_of)
    def presented(line):
        return -line.balance if line.account_type in {"liability", "equity", "revenue"} else line.balance

    totals = {}
    by_code = {line.code: presented(line) for line in lines}
    for line in lines:
        totals[line.account_type] = totals.get(line.account_type, Decimal("0")) + presented(line)
    assets = totals.get("asset", Decimal("0"))
    liabilities = totals.get("liability", Decimal("0"))
    book_equity = totals.get("equity", Decimal("0"))
    revenue = totals.get("revenue", Decimal("0"))
    expenses = totals.get("expense", Decimal("0"))
    profit = revenue - expenses
    equity = book_equity + profit
    liquid = by_code.get("1000", Decimal("0")) + by_code.get("1010", Decimal("0"))
    receivables = by_code.get("1100", Decimal("0")) + by_code.get("1110", Decimal("0")) + by_code.get("1120", Decimal("0"))

    def ratio(n, d):
        return None if not d else (n / d).quantize(Decimal("0.0001"))

    return {
        "as_of": as_of,
        "net_profit_margin": ratio(profit, revenue),
        "return_on_assets": ratio(profit, assets),
        "debt_to_equity": ratio(liabilities, equity),
        "cash_to_liabilities": ratio(liquid, liabilities),
        "loan_receivables_to_assets": ratio(receivables, assets),
    }


@router.post("/company/share-issues", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def company_share_issue(
    payload: ShareIssueCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    branch = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    entry = post_share_issue(
        db, company_id=selected_company_id, branch_id=branch,
        shares_issued=payload.shares_issued,
        nominal_value_per_share=payload.nominal_value_per_share,
        issue_price_per_share=payload.issue_price_per_share,
        settlement_account_code=payload.settlement_account_code,
        description=payload.description,
        reference_id=payload.reference_id or str(uuid4()),
        user_id=context.user.id, entry_date=payload.entry_date,
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.post("/company/dividends", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def company_dividend(
    payload: DividendPaymentCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    branch = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    entry = post_dividend_payment(
        db, company_id=selected_company_id, branch_id=branch,
        amount=payload.amount, settlement_account_code=payload.settlement_account_code,
        description=payload.description, reference_id=payload.reference_id or str(uuid4()),
        user_id=context.user.id, entry_date=payload.entry_date,
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.post("/company/corporation-tax", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def company_corporation_tax(
    payload: CorporationTaxCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    branch = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    entry = post_corporation_tax_charge(
        db, company_id=selected_company_id, branch_id=branch,
        amount=payload.amount, description=payload.description,
        reference_id=payload.reference_id or str(uuid4()),
        user_id=context.user.id, entry_date=payload.entry_date,
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.post("/company/loan-notes", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def company_loan_notes(
    payload: LoanNoteIssueCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    branch = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    entry = post_loan_note_issue(
        db, company_id=selected_company_id, branch_id=branch,
        amount=payload.amount, settlement_account_code=payload.settlement_account_code,
        description=payload.description, reference_id=payload.reference_id or str(uuid4()),
        user_id=context.user.id, entry_date=payload.entry_date,
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.get("/governance/modern-practice-readiness")
def modern_accounting_readiness(
    company_id: UUID | None = None,
    from_date: date = Query(...),
    to_date: date = Query(...),
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return accounting_modern_practice_readiness(
        db,
        company_id=selected_company_id,
        from_date=from_date,
        to_date=to_date,
        branch_id=selected_branch_id,
    )


@router.get("/analysis/ratios")
def accounting_ratios(
    company_id: UUID | None = None,
    from_date: date = Query(...),
    to_date: date = Query(...),
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return financial_ratio_analysis(
        db,
        company_id=selected_company_id,
        from_date=from_date,
        to_date=to_date,
        branch_id=selected_branch_id,
    )


@router.get("/company/changes-in-equity")
def company_changes_in_equity(
    company_id: UUID | None = None,
    from_date: date = Query(...),
    to_date: date = Query(...),
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    branch = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return statement_of_changes_in_equity(
        db, company_id=selected_company_id, from_date=from_date, to_date=to_date, branch_id=branch
    )


@router.post("/inventory/valuation")
def inventory_valuation(
    payload: InventoryValuationRequest,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    resolve_scope(context, company_id)
    return value_inventory_lower_of_cost_and_nrv(
        [item.model_dump() for item in payload.items]
    )


@router.post("/capital-expenditure/assess")
def capital_expenditure_assessment(
    payload: CapitalExpenditureAssessment,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    resolve_scope(context, company_id)
    return assess_capital_expenditure(
        [item.model_dump() for item in payload.components],
        borrowing_costs_directly_attributable=payload.borrowing_costs_directly_attributable,
        asset_requires_substantial_time_to_prepare=payload.asset_requires_substantial_time_to_prepare,
    )


@router.post("/adjustments/accrued-income", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def accrued_income_adjustment(
    payload: AccruedIncomeAdjustmentCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    entry = post_accrued_income_adjustment(
        db,
        company_id=selected_company_id,
        branch_id=selected_branch_id,
        amount=payload.amount,
        revenue_account_code=payload.revenue_account_code,
        description=payload.description,
        reference_id=payload.reference_id or str(uuid4()),
        user_id=context.user.id,
        entry_date=payload.entry_date,
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.post("/adjustments/depreciation", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def depreciation_adjustment(
    payload: DepreciationAdjustmentCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    branch = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    entry = post_depreciation_adjustment(
        db, company_id=selected_company_id, branch_id=branch, amount=payload.amount,
        description=payload.description, reference_id=payload.reference_id or str(uuid4()),
        user_id=context.user.id, entry_date=payload.entry_date,
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.post("/adjustments/accrual", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def accrual_adjustment(
    payload: AccrualAdjustmentCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    branch = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    entry = post_accrual_adjustment(
        db, company_id=selected_company_id, branch_id=branch, amount=payload.amount,
        expense_account_code=payload.expense_account_code, description=payload.description,
        reference_id=payload.reference_id or str(uuid4()), user_id=context.user.id,
        entry_date=payload.entry_date,
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.post("/adjustments/prepayment", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def prepayment_adjustment(
    payload: PrepaymentAdjustmentCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    branch = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    entry = post_prepayment_adjustment(
        db, company_id=selected_company_id, branch_id=branch, amount=payload.amount,
        expense_account_code=payload.expense_account_code, description=payload.description,
        reference_id=payload.reference_id or str(uuid4()), user_id=context.user.id,
        entry_date=payload.entry_date,
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.post("/adjustments/doubtful-debt-allowance", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def doubtful_debt_allowance_adjustment(
    payload: DoubtfulDebtAllowanceCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    branch = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    entry = post_doubtful_debt_allowance(
        db, company_id=selected_company_id, branch_id=branch, amount=payload.amount,
        direction=payload.direction, description=payload.description,
        reference_id=payload.reference_id or str(uuid4()), user_id=context.user.id,
        entry_date=payload.entry_date,
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.get("/controls/error-diagnostics")
def error_diagnostics(
    company_id: UUID | None = None,
    from_date: date = Query(...),
    to_date: date = Query(...),
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return accounting_error_diagnostics(
        db,
        company_id=selected_company_id,
        from_date=from_date,
        to_date=to_date,
        branch_id=selected_branch_id,
    )


@router.get("/controls/incomplete-records")
def incomplete_records(
    company_id: UUID | None = None,
    from_date: date = Query(...),
    to_date: date = Query(...),
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return incomplete_records_control(
        db,
        company_id=selected_company_id,
        from_date=from_date,
        to_date=to_date,
        branch_id=selected_branch_id,
    )


@router.get("/receipts-and-payments")
def receipts_and_payments(
    company_id: UUID | None = None,
    from_date: date = Query(...),
    to_date: date = Query(...),
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return receipts_and_payments_summary(
        db,
        company_id=selected_company_id,
        from_date=from_date,
        to_date=to_date,
        branch_id=selected_branch_id,
    )


@router.get("/cash-flow")
def statement_of_cash_flows(
    company_id: UUID | None = None,
    from_date: date = Query(...),
    to_date: date = Query(...),
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    if from_date > to_date:
        raise HTTPException(status_code=422, detail="from_date must not be after to_date")
    return cash_flow_statement(
        db, company_id=selected_company_id, from_date=from_date, to_date=to_date,
        branch_id=selected_branch_id,
    )


@router.post("/vat/transactions", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def post_vat(
    payload: VatTransactionCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    branch = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    entry = post_vat_transaction(
        db,
        company_id=selected_company_id,
        branch_id=branch,
        transaction_type=payload.transaction_type,
        net_amount=payload.net_amount,
        vat_amount=payload.vat_amount,
        account_code=payload.account_code,
        settlement_account_code=payload.settlement_account_code,
        vat_registered=payload.vat_registered,
        description=payload.description,
        reference_id=payload.reference_id or str(uuid4()),
        user_id=context.user.id,
        entry_date=payload.entry_date,
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.get("/period-close-checklist")
def period_close_checklist(
    company_id: UUID | None = None,
    to_date: date = Query(default_factory=date.today),
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    """Control-oriented close checklist before a period can be locked/closed."""
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    key, _ = scope_key(selected_company_id)
    ensure_chart(db, company_id=selected_company_id)
    db.flush()

    lines = trial_balance_data(db, key, None, to_date, selected_branch_id)
    total_debit = sum((line.debit for line in lines), Decimal("0"))
    total_credit = sum((line.credit for line in lines), Decimal("0"))
    suspense = next((line.balance for line in lines if line.code == "2990"), Decimal("0"))

    drafts = db.query(JournalEntry.id).filter(
        JournalEntry.company_id == selected_company_id,
        JournalEntry.entry_date <= to_date,
        JournalEntry.status == "draft",
    )
    unmatched_bank = db.query(BankStatementLine.id).filter(
        BankStatementLine.company_id == selected_company_id,
        BankStatementLine.transaction_date <= to_date,
        BankStatementLine.status == "unmatched",
    )
    approvals = db.query(ApprovalRequest.id).filter(
        ApprovalRequest.company_id == selected_company_id,
        ApprovalRequest.status == "pending",
    )
    open_reconciliations = db.query(ReconciliationBatch.id).filter(
        ReconciliationBatch.company_id == selected_company_id,
        ReconciliationBatch.period_end <= to_date,
        ReconciliationBatch.status != "closed",
    )
    if selected_branch_id:
        drafts = drafts.filter(JournalEntry.branch_id == selected_branch_id)
        unmatched_bank = unmatched_bank.filter(BankStatementLine.branch_id == selected_branch_id)
        approvals = approvals.filter(
            (ApprovalRequest.branch_id == selected_branch_id) | (ApprovalRequest.branch_id.is_(None))
        )
        open_reconciliations = open_reconciliations.filter(
            (ReconciliationBatch.branch_id == selected_branch_id) | (ReconciliationBatch.branch_id.is_(None))
        )

    checks = {
        "trial_balance_balanced": total_debit == total_credit,
        "suspense_cleared": suspense == 0,
        "draft_journals_cleared": drafts.count() == 0,
        "bank_lines_reconciled": unmatched_bank.count() == 0,
        "pending_financial_approvals_cleared": approvals.count() == 0,
        "reconciliation_batches_closed": open_reconciliations.count() == 0,
    }
    return {
        "as_of": to_date,
        "branch_id": str(selected_branch_id) if selected_branch_id else None,
        "ready_to_close": all(checks.values()),
        "checks": checks,
        "amounts": {
            "total_debit": total_debit,
            "total_credit": total_credit,
            "trial_balance_difference": total_debit - total_credit,
            "suspense_balance": suspense,
        },
        "counts": {
            "draft_journals": drafts.count(),
            "unmatched_bank_lines": unmatched_bank.count(),
            "pending_approvals": approvals.count(),
            "open_reconciliation_batches": open_reconciliations.count(),
        },
    }


@router.post("/suspense/corrections", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def suspense_correction(
    payload: SuspenseCorrectionCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    """Correct an identified posting error through an auditable journal, never by deleting history."""
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    branch = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    entry = post_suspense_correction(
        db,
        company_id=selected_company_id,
        branch_id=branch,
        amount=payload.amount,
        target_account_code=payload.target_account_code,
        target_side=payload.target_side,
        description=payload.description,
        reference_id=payload.reference_id or str(uuid4()),
        user_id=context.user.id,
        entry_date=payload.entry_date,
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.get("/assets", response_model=list[FixedAssetRead])
def list_fixed_assets(
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    include_disposed: bool = True,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    query = fixed_asset_query(db, company_id=selected_company_id, branch_id=selected_branch_id)
    if not include_disposed:
        query = query.filter_by(status="active")
    return [asset_payload(row) for row in query.order_by("reference").all()]


@router.post("/assets", response_model=FixedAssetRead, status_code=status.HTTP_201_CREATED)
def register_fixed_asset(
    payload: FixedAssetCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    asset = create_fixed_asset(
        db,
        company_id=selected_company_id,
        branch_id=selected_branch_id,
        reference=payload.reference,
        name=payload.name,
        description=payload.description,
        acquisition_date=payload.acquisition_date,
        cost=payload.cost,
        residual_value=payload.residual_value,
        useful_life_years=payload.useful_life_years,
        depreciation_method=payload.depreciation_method,
        depreciation_rate=payload.depreciation_rate,
        location=payload.location,
        serial_number=payload.serial_number,
        assigned_to=payload.assigned_to,
        user_id=context.user.id,
        settlement_account_code=payload.settlement_account_code,
        post_acquisition=payload.post_acquisition,
    )
    db.commit()
    db.refresh(asset)
    return asset_payload(asset)


@router.get("/assets/{asset_id}", response_model=FixedAssetRead)
def fixed_asset_detail(
    asset_id: UUID,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, None)
    asset = fixed_asset_query(db, company_id=selected_company_id, branch_id=selected_branch_id).filter_by(id=asset_id).first()
    if not asset:
        raise HTTPException(status_code=404, detail="Fixed asset not found")
    return asset_payload(asset)


@router.post("/assets/{asset_id}/depreciate")
def depreciate_fixed_asset(
    asset_id: UUID,
    payload: FixedAssetDepreciationRun,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, None)
    asset = fixed_asset_query(db, company_id=selected_company_id, branch_id=selected_branch_id).filter_by(id=asset_id).with_for_update().first()
    if not asset:
        raise HTTPException(status_code=404, detail="Fixed asset not found")
    amount = calculate_fixed_asset_depreciation(asset, period_start=payload.period_start, period_end=payload.period_end)
    entry = post_fixed_asset_depreciation(
        db, asset=asset, period_start=payload.period_start, period_end=payload.period_end,
        user_id=context.user.id,
    )
    db.commit()
    db.refresh(asset)
    return {
        "asset": asset_payload(asset),
        "depreciation_amount": amount,
        "journal_entry_id": str(entry.id) if entry else None,
    }


@router.post("/assets/{asset_id}/dispose")
def dispose_registered_fixed_asset(
    asset_id: UUID,
    payload: FixedAssetDisposeCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, None)
    asset = fixed_asset_query(db, company_id=selected_company_id, branch_id=selected_branch_id).filter_by(id=asset_id).with_for_update().first()
    if not asset:
        raise HTTPException(status_code=404, detail="Fixed asset not found")
    entry = dispose_fixed_asset(
        db,
        asset=asset,
        disposal_date=payload.disposal_date,
        proceeds=payload.proceeds,
        settlement_account_code=payload.settlement_account_code,
        description=payload.description,
        user_id=context.user.id,
    )
    db.commit()
    db.refresh(asset)
    return {"asset": asset_payload(asset), "journal_entry_id": str(entry.id)}


@router.get("/controls/loan-receivables")
def loan_receivables_control(
    company_id: UUID | None = None,
    as_of: date = Query(default_factory=date.today),
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return loan_receivables_control_reconciliation(
        db,
        company_id=selected_company_id,
        as_of=as_of,
        branch_id=selected_branch_id,
    )


@router.post("/write-offs/loans", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def write_off_loan_receivable(
    payload: LoanWriteOffCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    entry = post_loan_write_off(
        db,
        company_id=selected_company_id,
        loan_id=payload.loan_id,
        write_off_date=payload.write_off_date,
        description=payload.description,
        user_id=context.user.id,
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.get("/period-close-pack")
def accounting_period_close_pack(
    from_date: date = Query(...),
    to_date: date = Query(...),
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return period_close_pack(
        db,
        company_id=selected_company_id,
        period_start=from_date,
        period_end=to_date,
        branch_id=selected_branch_id,
    )


@router.post("/assets/depreciate-period")
def depreciate_assets_for_period(
    payload: FixedAssetDepreciationRun,
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    result = depreciate_all_fixed_assets_for_period(
        db,
        company_id=selected_company_id,
        period_start=payload.period_start,
        period_end=payload.period_end,
        branch_id=selected_branch_id,
        user_id=context.user.id,
    )
    db.commit()
    return result


@router.post("/adjustments/{entry_id}/reverse", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def reverse_adjustment_next_period(
    entry_id: UUID,
    payload: PeriodAdjustmentReversalCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    entry = reverse_period_adjustment(
        db,
        company_id=selected_company_id,
        journal_entry_id=entry_id,
        reversal_date=payload.reversal_date,
        description=payload.description,
        user_id=context.user.id,
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.get("/statement-of-changes-in-equity")
def statement_of_changes_in_equity(
    company_id: UUID | None = None,
    from_date: date = Query(...),
    to_date: date = Query(...),
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    if from_date > to_date:
        raise HTTPException(status_code=422, detail="from_date must not be after to_date")
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    key, _ = scope_key(selected_company_id)
    ensure_chart(db, company_id=selected_company_id)
    db.flush()

    opening_lines = trial_balance_data(db, key, None, from_date.fromordinal(from_date.toordinal() - 1), selected_branch_id)
    period_lines = trial_balance_data(db, key, from_date, to_date, selected_branch_id)

    def presented(line):
        return -line.balance if line.account_type in {"liability", "equity", "revenue"} else line.balance

    opening_equity = sum((presented(line) for line in opening_lines if line.account_type == "equity"), Decimal("0"))
    opening_profit = (
        sum((presented(line) for line in opening_lines if line.account_type == "revenue"), Decimal("0"))
        - sum((presented(line) for line in opening_lines if line.account_type == "expense"), Decimal("0"))
    )
    period_profit = (
        sum((presented(line) for line in period_lines if line.account_type == "revenue"), Decimal("0"))
        - sum((presented(line) for line in period_lines if line.account_type == "expense"), Decimal("0"))
    )

    by_code = {line.code: presented(line) for line in period_lines}
    owner_capital_movement = by_code.get("3000", Decimal("0"))
    retained_earnings_movement = by_code.get("3100", Decimal("0"))
    distributions = -by_code.get("3200", Decimal("0"))
    opening_total_equity = opening_equity + opening_profit
    closing_total_equity = opening_total_equity + owner_capital_movement + retained_earnings_movement + period_profit - distributions

    return {
        "from_date": from_date,
        "to_date": to_date,
        "branch_id": str(selected_branch_id) if selected_branch_id else None,
        "opening_equity": opening_total_equity,
        "owner_capital_movement": owner_capital_movement,
        "retained_earnings_adjustments": retained_earnings_movement,
        "profit_or_loss_for_period": period_profit,
        "drawings_and_distributions": distributions,
        "closing_equity": closing_total_equity,
    }


@router.get("/controls/transaction-coverage")
def accounting_transaction_coverage(
    from_date: date = Query(...),
    to_date: date = Query(...),
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return transaction_accounting_coverage(
        db,
        company_id=selected_company_id,
        from_date=from_date,
        to_date=to_date,
        branch_id=selected_branch_id,
    )


@router.post("/recoveries/written-off-loans", response_model=JournalEntryRead, status_code=status.HTTP_201_CREATED)
def recover_written_off_loan(
    payload: WrittenOffLoanRecoveryCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    entry = record_written_off_loan_recovery(
        db,
        company_id=selected_company_id,
        loan_id=payload.loan_id,
        amount=payload.amount,
        recovery_date=payload.recovery_date,
        payment_method=payload.payment_method,
        proof_reference=payload.proof_reference,
        description=payload.description,
        user_id=context.user.id,
    )
    db.commit()
    return entry_query(db, entry.scope_key).filter(JournalEntry.id == entry.id).first()


@router.get("/controls/electronic-clearing")
def electronic_clearing_control(
    as_of: date = Query(...),
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return electronic_clearing_reconciliation(
        db,
        company_id=selected_company_id,
        as_of=as_of,
        branch_id=selected_branch_id,
    )


@router.post("/controls/electronic-clearing/settlements", status_code=status.HTTP_201_CREATED)
def post_electronic_clearing_settlement(
    payload: ElectronicClearingSettlementCreate,
    company_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_write(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, payload.branch_id)
    result = record_electronic_clearing_settlement(
        db,
        company_id=selected_company_id,
        branch_id=selected_branch_id,
        settlement_date=payload.settlement_date,
        amount=payload.amount,
        direction=payload.direction,
        provider_reference=payload.provider_reference,
        proof_reference=payload.proof_reference,
        notes=payload.notes,
        user_id=context.user.id,
    )
    db.commit()
    return result


@router.get("/controls/electronic-clearing/aging")
def electronic_clearing_aging_control(
    as_of: date = Query(...),
    stale_after_days: int = Query(default=5, ge=0, le=365),
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return electronic_clearing_aging(
        db,
        company_id=selected_company_id,
        as_of=as_of,
        branch_id=selected_branch_id,
        stale_after_days=stale_after_days,
    )


@router.get("/controls/bank-settlement-chain")
def bank_settlement_chain_control(
    from_date: date = Query(...),
    to_date: date = Query(...),
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: TenantContext = Depends(get_user_context),
):
    require_read(context)
    selected_company_id = resolve_scope(context, company_id)
    if not selected_company_id:
        raise HTTPException(status_code=422, detail="Select a company")
    selected_branch_id = resolve_branch_scope(db, context, selected_company_id, branch_id)
    return bank_settlement_chain(
        db,
        company_id=selected_company_id,
        from_date=from_date,
        to_date=to_date,
        branch_id=selected_branch_id,
    )
