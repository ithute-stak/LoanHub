"""Direct Micro Loan settlements and top-ups use distinct first-cycle rules."""
from datetime import date, datetime
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from database.models.enums import LoanCalculationMethod, LoanStatus, PaymentMethod
from services import early_settlement_service as service
from services import top_up_settlement as topup
from services.lelefa_paygate_service import initiate_borrower_settlement_checkout

FLAG = "LOANHUB_MICRO_SETTLEMENT_MINIMUM_COMPANIES"
TODAY = date(2026, 12, 23)


@pytest.fixture
def case(monkeypatch):
    db = MagicMock()
    query = db.query.return_value.filter.return_value
    query.first.return_value = None
    query.order_by.return_value.all.return_value = []
    loan = SimpleNamespace(
        id=uuid4(), company_id=uuid4(), borrower_id=uuid4(), status=LoanStatus.ACTIVE,
        calculation_method=LoanCalculationMethod.MICRO_LOAN, calculation_breakdown={"total_interest": "313.60"},
        disbursed_at=datetime(2026, 12, 23), principal_amount=D("800"), interest_rate=D("20"),
        repayment_period=3, total_repayable=D("1113.60"), balance=D("1113.60"), amount_paid=D("0"),
        installment_amount=D("371.20"), processing_fee=D("0"), maturity_date=date(2027, 2, 25),
        installments=[
            SimpleNamespace(id=uuid4(), installment_number=n, due_date=due, status="pending",
                            paid_amount=D("0"), paid_at=None, is_superseded=False, superseded_at=None)
            for n, due in enumerate([date(2026, 12, 25), date(2027, 1, 25), date(2027, 2, 25)], 1)
        ],
    )
    monkeypatch.setenv(FLAG, str(loan.company_id))
    monkeypatch.setattr(service, "current_payment_date", lambda: TODAY)
    monkeypatch.setattr(topup, "current_payment_date", lambda: TODAY)
    return db, loan


def preview(db, loan, day=TODAY):
    return service.quote_early_settlement(
        db, loan=loan, settlement_date=day, quoted_by_user_id=uuid4(), persist=False,
    )


def test_same_day_quote_and_topup_are_isolated(case):
    db, loan = case
    quote = preview(db, loan)
    assert quote.settlement_amount == D("960")
    assert quote.settlement_interest == D("160")
    assert quote.settlement_principal == D("800")
    assert quote.unearned_interest_rebate == D("153.60")
    assert quote.chargeable_periods == 1
    assert quote.calculation_snapshot["settlement"]["basis"] == "micro_loan_minimum_one_month"
    service.require_current_settlement_terms(quote)
    roll = topup.preview_top_up_settlement(db, loan=loan, actor_user_id=uuid4())
    assert (roll.settlement_amount, roll.chargeable_periods) == (D("800"), 0)
    assert topup.replacement_principal(roll, D("500")) == D("1300")
    assert loan.balance == D("1113.60") and loan.status == LoanStatus.ACTIVE
    db.add.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize("day, periods, amount", [
    (date(2026, 12, 24), 1, "960"),
    (date(2026, 12, 25), 1, "960"),
    (date(2027, 1, 24), 1, "960"),
    (date(2027, 1, 25), 2, "1056"),
])
def test_minimum_does_not_add_a_second_charge(case, monkeypatch, day, periods, amount):
    db, loan = case
    monkeypatch.setattr(service, "current_payment_date", lambda: day)
    quote = preview(db, loan, day)
    assert (quote.chargeable_periods, quote.settlement_amount) == (periods, D(amount))


@pytest.mark.parametrize("channel", ["cash", "approval", "checkout"])
def test_unpaid_old_quote_requires_requote_without_posting(case, monkeypatch, channel):
    db, loan = case
    monkeypatch.setenv(FLAG, str(uuid4()))
    old = preview(db, loan)
    old.id = uuid4()
    assert old.settlement_amount == D("800")
    service.require_current_settlement_terms(old)
    monkeypatch.setenv(FLAG, str(loan.company_id))
    old.status = "processing" if channel == "approval" else "quoted"
    lock = db.query.return_value.filter.return_value.with_for_update.return_value
    lock.first.return_value = lock.populate_existing.return_value.first.return_value = old
    args = dict(quote=old, initiated_by_user_id=uuid4(), agreement_note="Checked",
                agreement_reference=None, idempotency_key="test-key")
    with pytest.raises(HTTPException, match="first month's interest") as exc:
        if channel == "checkout":
            initiate_borrower_settlement_checkout(db, loan=loan, **args)
        else:
            service.initiate_early_settlement_payment(
                db, payment_method=PaymentMethod.CASH, borrower_acknowledged=True,
                review=MagicMock() if channel == "approval" else None, notes=None, **args,
            )
    assert exc.value.status_code == 409
    assert loan.balance == D("1113.60")
    db.add.assert_not_called()
    db.commit.assert_not_called()
