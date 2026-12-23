"""Behavioral checks for early-settlement finalization fail-closed paths.

No database writes or payment accounting side effects are performed here.
"""
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from database.models.enums import PaymentStatus
from services import early_settlement_service as service


class LockedQuery:
    def __init__(self, result):
        self.result = result
        self.locked = False

    def filter(self, *args):
        return self

    def with_for_update(self):
        self.locked = True
        return self

    def populate_existing(self):
        return self

    def first(self):
        assert self.locked, "Settlement quote must be row-locked"
        return self.result


class FakeSession:
    def __init__(self, quote):
        self.quote = quote
        self.query_calls = 0

    def query(self, model):
        self.query_calls += 1
        return LockedQuery(self.quote)


def test_finalization_is_idempotent_when_quote_already_settled(monkeypatch):
    quote = SimpleNamespace(id=uuid4(), status="settled")
    db = FakeSession(quote)
    payment = SimpleNamespace(status=PaymentStatus.SUCCEEDED)
    monkeypatch.setattr(service, "_quote_from_payment", lambda db, payment: quote)
    assert service.finalize_early_settlement_payment(db, payment) is quote
    assert service.finalize_early_settlement_payment(db, payment) is quote
    assert db.query_calls == 2
    assert quote.status == "settled"


@pytest.mark.parametrize("status", [PaymentStatus.FAILED, PaymentStatus.PENDING])
def test_finalization_rejects_unconfirmed_payment_before_loan_mutation(monkeypatch, status):
    quote = SimpleNamespace(id=uuid4(), status="processing")
    db = FakeSession(quote)
    payment = SimpleNamespace(status=status, amount=Decimal("100.00"))
    monkeypatch.setattr(service, "_quote_from_payment", lambda db, payment: quote)
    with pytest.raises(HTTPException) as error:
        service.finalize_early_settlement_payment(db, payment)
    assert error.value.status_code == 409
    assert db.query_calls == 1
    assert quote.status == "processing"


@pytest.mark.parametrize("confirmed,amount,reference", [
    (False, Decimal("2700.00"), "BOOK-001"),
    (True, None, "BOOK-001"),
    (True, Decimal("2699.99"), "BOOK-001"),
    (True, Decimal("2700.01"), "BOOK-001"),
    (True, Decimal("2700.00"), "   "),
    (True, Decimal("2700.00"), "x" * 161),
])
def test_cash_settlement_rejects_missing_or_incorrect_receipt_evidence(confirmed, amount, reference):
    quote = SimpleNamespace(settlement_amount=Decimal("2700.00"))
    with pytest.raises(HTTPException) as error:
        service.validate_cash_settlement_evidence(quote, confirmed, amount, reference)
    assert error.value.status_code == 422


def test_cash_settlement_accepts_exact_cash_and_explicit_receipt_evidence():
    quote = SimpleNamespace(settlement_amount=Decimal("2700.00"))
    service.validate_cash_settlement_evidence(quote, True, Decimal("2700.00"), "BOOK-001")


def test_future_quote_is_preview_only(monkeypatch):
    from datetime import date
    from services.lelefa_paygate_service import initiate_borrower_settlement_checkout
    from database.models.enums import PaymentMethod

    today = date(2025, 3, 6)
    monkeypatch.setattr(service, "current_payment_date", lambda: today)
    assert service.validate_settlement_posting_date(today) == today
    quote = SimpleNamespace(id=uuid4(), loan_id=uuid4(), settlement_date=date(2025, 3, 20),
                            status="quoted", payment_id=None, settlement_amount=Decimal("2400"),
                            original_amount_paid=Decimal("0"), quote_expires_at=service.datetime.max)
    quote.company_id = uuid4()
    quote.original_balance = quote.original_total_repayable = Decimal("2700")
    loan = SimpleNamespace(id=quote.loan_id, company_id=quote.company_id, amount_paid=Decimal("0"),
                           status=service.LoanStatus.ACTIVE, balance=quote.original_balance,
                           total_repayable=quote.original_total_repayable)
    db = FakeSession(quote)
    db.get = lambda *args: loan
    monkeypatch.setattr(service, "is_legacy_loan_locked", lambda *args: False)
    args = dict(quote=quote, initiated_by_user_id=uuid4(), agreement_note="confirmed",
                agreement_reference=None, idempotency_key="test")
    with pytest.raises(HTTPException, match="estimates only"):
        initiate_borrower_settlement_checkout(db, loan=loan, **args)
    def query(model):
        if model is service.LoanEarlySettlement:
            return LockedQuery(quote)
        if model is service.ClientCompanyLoan:
            return LockedQuery(loan)
        return SimpleNamespace(filter=lambda *args: SimpleNamespace(first=lambda: None))

    db.query = query
    for method in (PaymentMethod.CASH, PaymentMethod.LELEFAPAYGATE):
        with pytest.raises(HTTPException, match="estimates only"):
            service.initiate_early_settlement_payment(
                db, payment_method=method, borrower_acknowledged=True, notes=None, **args,
            )
    assert quote.status == "quoted" and quote.payment_id is None


def test_receipt_uses_linked_settlement_and_rejects_mismatch():
    from services.receipt_service import _allocation_breakdown

    payment = SimpleNamespace(id=uuid4(), company_id=uuid4(), loan_id=uuid4(), amount=Decimal("2400"),
                              provider_payload={"early_settlement_id": str(uuid4())})
    quote = SimpleNamespace(payment_id=payment.id, loan_id=payment.loan_id, company_id=payment.company_id,
                            settlement_principal=2000, settlement_interest=400, settlement_fees=0)
    db = SimpleNamespace(get=lambda *args: quote)
    assert _allocation_breakdown(db, payment) == (2000, 400, 0, 0)
    quote.settlement_interest = 399
    with pytest.raises(HTTPException, match="components"):
        _allocation_breakdown(db, payment)
    quote.company_id = uuid4()
    with pytest.raises(HTTPException, match="linked quote"):
        _allocation_breakdown(db, payment)
