from datetime import date
from decimal import Decimal
from types import SimpleNamespace as Row
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from routers.borrower_portal import Proposal, dates, facility, minor, apply


def test_month_end_preserves_original_day():
    assert dates(date(2028, 1, 31), 3) == ["2028-01-31", "2028-02-29", "2028-03-31"]


def test_ledger_balance_and_waiver_are_preserved():
    current = Row(installment_number=2, due_date=date(2027, 2, 1), total_due=Decimal("100"),
                  paid_amount=Decimal("0"), status="waived", is_superseded=False,
                  superseded_by_cycle_id=None)
    old = Row(installment_number=1, is_superseded=True)
    result = facility(Row(loan_reference="L", status="completed", balance=0, installments=[current, old]))
    assert result["balance_minor"] == 0
    assert [i["status"] for i in result["schedule"]] == ["waived"]
    with pytest.raises(HTTPException):
        minor("0.001")


def test_scope_mismatch_stops_before_database_access():
    proposal = Proposal(request_id=uuid4(), product_id=uuid4(), borrower_id=uuid4(),
                        company_id=uuid4(), amount_minor=10000, months=3,
                        first_due=date(2027, 1, 30), purpose="Education")
    for field in ("company_id", "borrower_id"):
        account = Row(company_id=proposal.company_id, borrower_id=proposal.borrower_id)
        setattr(account, field, uuid4())
        with pytest.raises(HTTPException) as error:
            apply(proposal, (account, uuid4()), None)
        assert error.value.status_code == 403
    with pytest.raises(ValidationError):
        Proposal(**proposal.model_dump(), status="approved")


def test_retry_does_not_create_another_draft():
    from unittest.mock import MagicMock
    from routers.borrower_portal import account_context
    account = Row(company_id=uuid4(), borrower_id=uuid4())
    user = uuid4()
    fields = account_context((account, user))
    assert fields.pop("user_id") == user
    payload = Proposal(**fields, request_id=uuid4(), product_id=uuid4(), amount_minor=105051,
                       months=3, first_due=date(2027, 1, 31), purpose="Fees")
    db = MagicMock()
    existing = Row(product_id=payload.product_id, requested_amount=Decimal("1050.51"),
                   term_count=3, first_payment_date=payload.first_due, purpose="Fees",
                   application_reference="WEB-1", status="draft")
    db.query.return_value.filter.return_value.one_or_none.return_value = existing
    assert apply(payload, (account, user), db)["application"]["reference"] == "WEB-1"
    payload.months = 4
    with pytest.raises(HTTPException) as error:
        apply(payload, (account, user), db)
    assert error.value.status_code == 409
    db.add.assert_not_called()
    db.commit.assert_not_called()
