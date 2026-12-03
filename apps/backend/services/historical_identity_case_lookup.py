"""Unmounted, minimal historical capture lookup for review.

Only a trusted authenticated TenantContext may be passed. This is a
capture-level evidence summary, not a global identity-group decision.
No identity values, financial amounts or bank details are returned.
"""
from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from core.access_control import TenantContext
from database.models.legacy_loan_capture import LegacyLoanCapture
from services.historical_identity_reviewer import require_historical_reviewer


@dataclass(frozen=True)
class HistoricalCaptureEvidence:
    capture_ref: UUID
    has_national_id: bool
    has_passport: bool
    has_borrower_link: bool
    has_company_account_link: bool
    has_loan_link: bool
    registration_enabled: bool = False
    automatic_repair_allowed: bool = False


def lookup_historical_capture(
    db: Session, context: TenantContext, capture_ref: UUID,
) -> HistoricalCaptureEvidence:
    unavailable = HTTPException(status_code=404, detail="Historical case unavailable")
    if type(capture_ref) is not UUID or not capture_ref.int:
        raise unavailable
    if db.get_bind().dialect.name != "postgresql" or not db.in_transaction():
        raise RuntimeError("Read-only PostgreSQL transaction required")
    if db.execute(text("SELECT current_setting('transaction_read_only')")).scalar_one() != "on":
        raise RuntimeError("Read-only PostgreSQL transaction required")
    model = LegacyLoanCapture
    scope_query = select(model.company_id, model.branch_id).where(model.id == capture_ref)
    if context.staff is not None:
        scope_query = scope_query.where(model.company_id == context.company_id)
        if context.branch_id is not None:
            scope_query = scope_query.where(model.branch_id == context.branch_id)
    scope = db.execute(scope_query).one_or_none()
    if scope is None:
        raise unavailable
    company_id, branch_id = scope
    try:
        require_historical_reviewer(context, company_id=company_id, branch_id=branch_id)
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        raise unavailable from None
    # Repeat trusted scope on the evidence query. Select booleans, not PII.
    from sqlalchemy import func
    query = select(
        (func.coalesce(func.btrim(model.national_id), "") != ""),
        (func.coalesce(func.btrim(model.passport_number), "") != ""),
        model.borrower_id.is_not(None),
        model.company_borrower_account_id.is_not(None),
        model.loan_id.is_not(None),
    ).where(
        model.id == capture_ref,
        model.company_id == company_id,
        model.branch_id == branch_id,
    )
    values = db.execute(query).one_or_none()
    if values is None:
        raise unavailable
    return HistoricalCaptureEvidence(capture_ref, *values)
