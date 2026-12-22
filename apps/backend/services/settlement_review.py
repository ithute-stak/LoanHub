"""Cash settlement reservations share the company approval ledger."""
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, text

from database.models.enums import PaymentDirection, PaymentMethod
from database.models.governance_control import ApprovalRequest
from database.models.payment import PaymentTransaction
from services.governance_control_service import create_approval, decide_approval

ACTION = "cash_early_settlement"
RESOURCE = "loan_early_settlement"


def reviews(db, company_id, loan_id):
    return db.query(ApprovalRequest).filter(
        ApprovalRequest.company_id == company_id,
        ApprovalRequest.action_type == ACTION,
        ApprovalRequest.resource_type == RESOURCE,
        ApprovalRequest.payload["loan_id"].astext == str(loan_id),
        ApprovalRequest.status == "pending",
    )


def normalized(value):
    return func.lower(func.regexp_replace(value, "[[:space:]]+", "", "g"))


def guard_reference(db, company_id, reference, current_id=None):
    # Serialize the check and reservation across branches through transaction end.
    db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
               {"scope": f"cash-settlement:{company_id}"})
    key = normalized(reference)
    posted = db.query(PaymentTransaction.id).filter(
        PaymentTransaction.company_id == company_id,
        PaymentTransaction.direction == PaymentDirection.INBOUND,
        normalized(PaymentTransaction.proof_reference) == key,
    ).first()
    reserved = db.query(ApprovalRequest.id).filter(
        ApprovalRequest.company_id == company_id,
        ApprovalRequest.action_type == ACTION,
        ApprovalRequest.status.in_(["pending", "approved"]),
        ApprovalRequest.id != current_id,
        normalized(ApprovalRequest.payload["reference"].astext) == key,
    ).first()
    if posted or reserved:
        raise HTTPException(409, "Receipt reference already used or reserved in this company")


def reserve(db, quote, loan, maker, reference, notes, historical):
    guard_reference(db, loan.company_id, reference)
    if reviews(db, loan.company_id, loan.id).first():
        raise HTTPException(409, "A settlement is awaiting review for this loan")
    request = create_approval(
        db, company_id=loan.company_id, branch_id=loan.branch_id,
        action_type=ACTION, resource_type=RESOURCE, resource_id=str(quote.id),
        idempotency_key=f"cash-settlement-review:{quote.id}", requested_by_user_id=maker,
        payload={"loan_id": str(loan.id), "reference": reference.strip(),
                 "amount": str(quote.settlement_amount), "date": quote.settlement_date.isoformat(),
                 "rebate": str(quote.unearned_interest_rebate), "notes": notes,
                 "agreement": quote.agreement_note, "historical": historical},
    )
    if request.status != "pending" or request.resource_id != str(quote.id):
        raise HTTPException(409, "Create a fresh quote for this request")
    db.commit()
    return request


def decide(db, loan, request_id, checker, approve, reason, receipt):
    from database.models.early_settlement import LoanEarlySettlement
    from services.early_settlement_service import initiate_early_settlement_payment

    request = reviews(db, loan.company_id, loan.id).filter(
        ApprovalRequest.id == request_id,
    ).with_for_update().populate_existing().first()
    if not request:
        raise HTTPException(409, "No matching pending settlement")
    if len(reason.strip()) < 3:
        raise HTTPException(422, "Enter a decision reason")
    decide_approval(db, approval=request, user_id=checker, approved=approve, reason=reason)
    quote = db.query(LoanEarlySettlement).filter(
        LoanEarlySettlement.id == UUID(request.resource_id),
        LoanEarlySettlement.company_id == loan.company_id,
        LoanEarlySettlement.loan_id == loan.id,
    ).with_for_update().populate_existing().first()
    if not quote or quote.status != "processing" or quote.payment_id:
        raise HTTPException(409, "Settlement is no longer awaiting cash approval")
    if not approve:
        quote.status = "expired"
        db.commit()
        return
    data = request.payload
    if not request.requested_by_user_id or loan.branch_id != request.branch_id:
        raise HTTPException(409, "Requester or branch changed. Reject and submit again.")
    if not receipt or receipt.strip() != data["reference"]:
        raise HTTPException(422, "Verify the original receipt reference")
    if (quote.settlement_date.isoformat() != data["date"]
            or quote.unearned_interest_rebate != Decimal(data["rebate"])
            or quote.agreement_note != data["agreement"]):
        raise HTTPException(409, "Quote changed. Reject and submit again.")
    initiate_early_settlement_payment(
        db, quote=quote, initiated_by_user_id=request.requested_by_user_id,
        payment_method=PaymentMethod.CASH, borrower_acknowledged=quote.borrower_acknowledged,
        cash_received_confirmed=True, cash_received_amount=Decimal(data["amount"]),
        cash_evidence_reference=data["reference"], agreement_note=data["agreement"],
        agreement_reference=quote.agreement_reference, notes=data["notes"],
        idempotency_key=f"approved-settlement:{request.id}", review=request,
    )
