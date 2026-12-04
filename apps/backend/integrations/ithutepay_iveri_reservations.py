"""Internal rehearsal reservation; caller must commit or roll back."""
from uuid import UUID
from datetime import timedelta
from sqlalchemy import update
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from database.models.client_loan_company import ClientCompanyLoan
from database.models.enums import LoanStatus
from database.models.iveri_allocation import IVeriAllocationReservation
from .ithutepay_iveri_allocation import preview_allocation, _identity
from .ithutepay_iveri_drafts import DraftEvidence
from .ithutepay_batlokoa_handshake import COMPANY_ID, BatlokoaHandshakeError


def reserve_fixture(db, *, verified_company_id, loan_id, expected_reference, expected_amount, evidence):
    if verified_company_id != COMPANY_ID or type(evidence) is not DraftEvidence:
        raise BatlokoaHandshakeError("Unverified rehearsal scope")
    company = UUID(verified_company_id)
    loan_uuid = UUID(_identity(loan_id))
    draft_uuid = UUID(_identity(evidence.draft_id))
    loan = db.scalar(select(ClientCompanyLoan).where(ClientCompanyLoan.id == loan_uuid,
        ClientCompanyLoan.company_id == company).with_for_update())
    if loan is None or loan.status not in (LoanStatus.ACTIVE, LoanStatus.DEFAULTED):
        raise BatlokoaHandshakeError("Unavailable eligible loan")
    if (loan.calculation_breakdown or {}).get("linked_rollover_out"):
        raise BatlokoaHandshakeError("Transferred loan requires review")
    preview = preview_allocation(verified_company_id=verified_company_id,loan_company_id=str(loan.company_id),
        loan_id=str(loan.id),expected_reference=expected_reference,expected_amount=expected_amount,
        outstanding=loan.balance,evidence=evidence)
    model = IVeriAllocationReservation
    now = db.scalar(select(func.clock_timestamp()))
    _expire_locked(db, company, loan_uuid, now)
    def existing():
        row = db.scalar(select(model).where(model.draft_id == draft_uuid))
        if row is not None:
            if (row.company_id != company or row.loan_id != loan_uuid or row.fingerprint != preview.fingerprint
                    or row.amount_minor != int(expected_amount*100) or row.reference != expected_reference
                    or row.state != "blocked"):
                raise BatlokoaHandshakeError("Conflicting allocation reservation")
        return row
    row = existing()
    if row is not None:
        return row
    # All reservation writers serialize on the same loan row. This is an
    # internal rehearsal cap, not a hold on the actual repayment ledger.
    reserved = db.scalar(select(func.coalesce(func.sum(model.amount_minor), 0)).where(
        model.company_id == company, model.loan_id == loan_uuid, model.state == "blocked"))
    if reserved + int(expected_amount*100) > int(loan.balance*100):
        raise BatlokoaHandshakeError("Aggregate reservations exceed outstanding balance")
    try:
        with db.begin_nested():
            row = model(company_id=company,loan_id=loan_uuid,draft_id=draft_uuid,
                reference=expected_reference,fingerprint=preview.fingerprint,
                amount_minor=int(expected_amount*100),observed_balance_minor=int(loan.balance*100),
                state="blocked",expires_at=now+timedelta(minutes=30))
            db.add(row)
            db.flush()
    except IntegrityError:
        row = existing()
        if row is None:
            raise BatlokoaHandshakeError("Conflicting allocation reference") from None
    return row


def _expire_locked(db, company, loan_id, now):
    """Caller holds the loan row lock; legacy undated records do not auto-expire."""
    model = IVeriAllocationReservation
    db.execute(update(model).where(model.company_id == company,model.loan_id == loan_id,
        model.state == "blocked",model.expires_at.is_not(None),model.expires_at <= now
    ).values(state="expired",released_at=now))


def release_fixture(db, *, verified_company_id, loan_id, draft_id, reason):
    """Internal cancellation or expiry; never cancel or refund a provider payment."""
    if verified_company_id != COMPANY_ID or reason not in ("cancelled","expired"):
        raise BatlokoaHandshakeError("Invalid rehearsal release scope")
    company = UUID(verified_company_id)
    loan_uuid = UUID(_identity(loan_id))
    draft_uuid = UUID(_identity(draft_id))
    loan = db.scalar(select(ClientCompanyLoan).where(ClientCompanyLoan.id == loan_uuid,
        ClientCompanyLoan.company_id == company).with_for_update())
    if loan is None:
        raise BatlokoaHandshakeError("Loan unavailable")
    model = IVeriAllocationReservation
    row = db.scalar(select(model).where(model.company_id == company,model.loan_id == loan_uuid,
        model.draft_id == draft_uuid).with_for_update())
    if row is None:
        raise BatlokoaHandshakeError("Reservation unavailable")
    if row.state == reason:
        return row
    if row.state != "blocked":
        raise BatlokoaHandshakeError("Reservation already released")
    now = db.scalar(select(func.clock_timestamp()))
    if reason == "expired" and (row.expires_at is None or row.expires_at > now):
        raise BatlokoaHandshakeError("Reservation has not reached expiry")
    row.state = reason
    row.released_at = now
    db.flush()
    return row
