from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from database.models.enums import TreasuryDirection
from services import accounting_service, early_settlement_service, treasury_service
from services.governance_control_service import _reverse_cash_settlement


@pytest.mark.parametrize("scenario", ["missing", "duplicate", "void", "amount", "locked", "journal", "ok"])
def test_settlement_adjustment_requires_all_records(monkeypatch, scenario):
    payment = SimpleNamespace(id=uuid4(), company_id=uuid4(), loan_id=uuid4(), amount=1200)
    quote = SimpleNamespace(status="settled", payment_id=payment.id, company_id=payment.company_id,
                            loan_id=payment.loan_id, settlement_amount=1200)
    entry = SimpleNamespace(direction=TreasuryDirection.MONEY_IN, is_voided=scenario == "void",
                            amount=1000 if scenario == "amount" else 1200)
    entries = {"missing": [], "duplicate": [entry, entry]}.get(scenario, [entry])
    db = SimpleNamespace()
    db.query = db.filter = db.with_for_update = lambda *args: db
    db.all = lambda: entries
    calls = []

    def void(*args, **kwargs):
        if scenario == "locked":
            raise HTTPException(409, "locked")
        calls.append("cash")

    monkeypatch.setattr(early_settlement_service, "_quote_from_payment", lambda *args: quote)
    monkeypatch.setattr(treasury_service, "void_treasury_entry", void)
    monkeypatch.setattr(early_settlement_service, "reverse_early_settlement",
                        lambda *args: calls.append("loan") or True)
    monkeypatch.setattr(accounting_service, "record_reversal_accounting",
                        lambda *args: None if scenario == "journal" else calls.append("journal") or True)
    if scenario == "ok":
        _reverse_cash_settlement(db, payment, uuid4(), "verified correction")
        assert calls == ["cash", "loan", "journal"]
    else:
        with pytest.raises(HTTPException) as error:
            _reverse_cash_settlement(db, payment, uuid4(), "verified correction")
        assert error.value.status_code == 409
        assert calls == (["cash", "loan"] if scenario == "journal" else [])
