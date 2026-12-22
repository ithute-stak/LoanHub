from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from database.models.enums import LoanStatus, PaymentMethod
from services import early_settlement_service as service, settlement_review as review


def fixture(monkeypatch):
    maker, company, branch = uuid4(), uuid4(), uuid4()
    monkeypatch.setattr(service, "current_payment_date", lambda: datetime.now(timezone.utc).date())
    loan = SimpleNamespace(id=uuid4(), company_id=company, branch_id=branch,
                           status=LoanStatus.ACTIVE, balance=120, total_repayable=120,
                           amount_paid=0, borrower_id=uuid4(), loan_request_id=None)
    quote = SimpleNamespace(id=uuid4(), loan_id=loan.id, company_id=company, status="quoted",
                            quote_expires_at=datetime.now(timezone.utc) + timedelta(days=1),
                            original_amount_paid=0, original_total_repayable=120, original_balance=120,
                            settlement_amount=Decimal("100"), unearned_interest_rebate=Decimal("20"),
                            settlement_date=service.current_payment_date(), payment_id=None)
    db = MagicMock()
    query = db.query.return_value
    query.filter.return_value = query.with_for_update.return_value = query.populate_existing.return_value = query
    monkeypatch.setattr(service, "is_legacy_loan_locked", lambda *args: False)
    monkeypatch.setattr(service, "finalize_early_settlement_payment", MagicMock())
    return db, query, maker, loan, quote


def submit(db, query, maker, loan, quote):
    query.first.side_effect = [quote, None, loan, None, None, None, None, None]
    return service.initiate_early_settlement_payment(
        db, quote=quote, initiated_by_user_id=maker, payment_method=PaymentMethod.CASH,
        borrower_acknowledged=True, agreement_note="signed", agreement_reference=None,
        notes=None, idempotency_key=None, cash_received_confirmed=True,
        cash_received_amount=Decimal("100"), cash_evidence_reference="RCPT-100",
    )


@pytest.mark.parametrize("outcome", ["self", "reject", "approve", "wrong_receipt", "stale", "repeat"])
def test_independent_review(monkeypatch, outcome):
    db, query, maker, loan, quote = fixture(monkeypatch)
    def build(**values):
        return SimpleNamespace(id=uuid4(), status="pending", **values)
    from services import governance_control_service
    monkeypatch.setattr(governance_control_service, "ApprovalRequest", MagicMock(side_effect=build))
    request = submit(db, query, maker, loan, quote)
    assert request.status == "pending" and quote.status == "processing"
    assert quote.payment_id is None and loan.balance == 120
    service.finalize_early_settlement_payment.assert_not_called()
    checker = maker if outcome == "self" else uuid4()
    query.first.side_effect = [None] if outcome == "repeat" else [request, quote, quote, None, loan, None, None]
    if outcome == "stale":
        loan.amount_paid = 5
    db.commit.reset_mock()
    def decision():
        review.decide(db, loan, request.id, checker, outcome != "reject", "verified",
                      "OTHER" if outcome == "wrong_receipt" else "RCPT-100")
    if outcome in ("self", "wrong_receipt", "stale", "repeat"):
        with pytest.raises(HTTPException):
            decision()
        db.commit.assert_not_called()
        service.finalize_early_settlement_payment.assert_not_called()
    elif outcome == "reject":
        decision()
        assert request.status == "rejected" and quote.status == "expired"
        service.finalize_early_settlement_payment.assert_not_called()
    else:
        monkeypatch.setattr(service, "PaymentTransaction", MagicMock(
            side_effect=lambda **kw: SimpleNamespace(id=uuid4(), **kw)))
        monkeypatch.setattr(service, "CashTransaction", MagicMock())
        decision()
        payment = service.finalize_early_settlement_payment.call_args.args[1]
        assert payment.verified_by_user_id == checker
        assert payment.initiated_by_user_id == maker
        assert payment.provider_payload["approval_id"] == str(request.id)
        db.commit.assert_called_once()


@pytest.mark.parametrize("posted,reserved", [(True, False), (False, True)])
def test_reference_conflicts(monkeypatch, posted, reserved):
    db, query, _, loan, _ = fixture(monkeypatch)
    query.first.side_effect = [posted, reserved]
    with pytest.raises(HTTPException) as error:
        review.guard_reference(db, loan.company_id, " Receipt 99 ")
    assert error.value.status_code == 409
    db.execute.assert_called_once()


@pytest.mark.parametrize("outcome", [
    "confirm", "reject", "suffix", "wrong_prefix", "no_reason", "historical",
    "other_company", "expired", "already_used", "day_changed", "stale_reject",
])
def test_requester_cash_decision(monkeypatch, outcome):
    from services import governance_control_service

    db, query, maker, loan, quote = fixture(monkeypatch)
    monkeypatch.setattr(review, "current_payment_date", service.current_payment_date)
    monkeypatch.setenv("LOANHUB_SELF_CONFIRM_CASH_COMPANIES",
                       str(uuid4() if outcome == "other_company" else loan.company_id))
    monkeypatch.setattr(governance_control_service, "ApprovalRequest", MagicMock(
        side_effect=lambda **kw: SimpleNamespace(id=uuid4(), status="pending", **kw)))
    request = submit(db, query, maker, loan, quote)
    db.commit.reset_mock()
    query.first.side_effect = [request, quote, quote, None, loan, True if outcome == "already_used" else None, None]
    if outcome == "historical":
        request.payload["historical"] = True
    if outcome in ("day_changed", "stale_reject"):
        request.payload["date"] = (service.current_payment_date() - timedelta(days=1)).isoformat()
    if outcome == "expired":
        quote.quote_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    approve = outcome not in ("reject", "no_reason", "stale_reject")
    reason = "" if approve or outcome == "no_reason" else "Cash entry incorrect"
    receipt = {"suffix": "100", "wrong_prefix": "OTHER-100"}.get(outcome, "RCPT-100")
    monkeypatch.setattr(service, "PaymentTransaction", MagicMock(
        side_effect=lambda **kw: SimpleNamespace(id=uuid4(), **kw)))
    monkeypatch.setattr(service, "CashTransaction", MagicMock())

    def act():
        review.decide(db, loan, request.id, maker, approve, reason, receipt if approve else None)

    if outcome not in ("confirm", "reject", "stale_reject"):
        with pytest.raises(HTTPException):
            act()
        db.commit.assert_not_called()
        service.finalize_early_settlement_payment.assert_not_called()
        return
    act()
    assert request.decided_by_user_id == maker and request.decided_at
    db.commit.assert_called_once()
    if approve:
        assert request.status == "approved"
        payment = service.finalize_early_settlement_payment.call_args.args[1]
        assert payment.verified_by_user_id == payment.initiated_by_user_id == maker
        assert payment.provider_payload["verification_mode"] == "self_confirmed"
    else:
        assert request.status == "rejected" and quote.status == "expired"
        assert request.decision_reason == reason and loan.balance == 120
        service.finalize_early_settlement_payment.assert_not_called()
    query.first.side_effect = [None]
    with pytest.raises(HTTPException):
        act()
    db.commit.assert_called_once()
