from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from routers import settlement_history as h


def case():
    qid = uuid4()
    return dict(quote_id=qid, linked_quote=str(qid), payment_id=uuid4(), branch_id=uuid4(),
                poster=uuid4(), verifier=uuid4(), settler=uuid4(), quote_status="settled",
                loan_status="completed", current_balance=0, amount="2400.00",
                recorded_amount="2400.00", payment_status="SUCCEEDED", adjustment=None,
                posted=datetime(2026, 11, 6, 11, 56), disbursed=datetime(2026, 11, 6, 11, 49),
                later_open=1, balance_before="2784.00", rebate="384.00")


def finding(kind="unpaid", received=None):
    return h.Finding(classification=kind, evidence="Book 123", notes="No receipt located",
                     expected_amount="2400.00", received_on=received)


@pytest.mark.parametrize("role", ["poster", "settler", "verifier", "requester"])
def test_excludes_original_staff_and_requester(role):
    row = case()
    item = SimpleNamespace(requested_by_user_id=uuid4())
    actor = row.get(role, item.requested_by_user_id)
    assert not h.independent(row, item, actor)
    assert h.independent(row, item, uuid4())


@pytest.mark.parametrize("change", [
    {"linked_quote": "other"}, {"adjustment": "pending_approval"}, {"payment_status": "REVERSED"},
    {"recorded_amount": "100.00"}, {"current_balance": 1}, {"loan_status": "active"},
])
def test_changed_payment_blocked(change):
    with pytest.raises(HTTPException):
        h.check_source({**case(), **change})


def test_dates(monkeypatch):
    monkeypatch.setattr(h, "current_payment_date", lambda: date(2026, 12, 22))
    row = case()
    h.validate(finding("verified", date(2026, 11, 6)), row)
    h.validate(finding("different_date", date(2026, 11, 20)), row)
    for item in (finding("verified"), finding("different_date", date(2026, 11, 6)),
                 finding("unpaid", date(2026, 11, 6)), finding("different_date", date(2026, 12, 25))):
        with pytest.raises(HTTPException):
            h.validate(item, row)


def test_approval_is_nonfinancial_and_cannot_be_replayed(monkeypatch):
    row, db = case(), MagicMock()
    ctx = SimpleNamespace(user=SimpleNamespace(id=uuid4()), company_id=uuid4())
    item = SimpleNamespace(id=uuid4(), requested_by_user_id=uuid4(), status="pending",
                           payload={"source": h.snapshot(row), "finding": finding().model_dump(mode="json")})
    monkeypatch.setattr(h, "locked", lambda *_: (row, item))
    request = MagicMock()
    monkeypatch.setattr(h, "request_payment_adjustment", request)
    data = h.Decision(approve=True, reason="Checked signed cash sheet", evidence="Sheet 456")
    row["later_open"] += 1
    with pytest.raises(HTTPException):
        h.decision(row["quote_id"], item.id, data, ctx, db)
    row["later_open"] -= 1
    h.decision(row["quote_id"], item.id, data, ctx, db)
    assert item.status == "approved"
    with pytest.raises(HTTPException):
        h.decision(row["quote_id"], item.id, data, ctx, db)
    request.assert_not_called()
    db.commit.assert_called_once()


def test_reversal_requires_latest_approved_unpaid_decision(monkeypatch):
    row, db = case(), MagicMock()
    ctx = SimpleNamespace(user=SimpleNamespace(id=uuid4()), company_id=uuid4(), is_platform_admin=False,
                          staff=SimpleNamespace(role=next(iter(h.COMPANY_MANAGEMENT_ROLES))))
    item = SimpleNamespace(id=uuid4(), requested_by_user_id=uuid4(), decided_by_user_id=uuid4(),
                           status="approved", payload={"source": h.snapshot(row)})
    monkeypatch.setattr(h, "locked", lambda *_: (row, item))
    request = MagicMock(return_value=SimpleNamespace(id=uuid4(), status="pending_approval"))
    monkeypatch.setattr(h, "request_payment_adjustment", request)
    for kind in ("verified", "different_date", "replacement", "investigating"):
        item.payload["finding"] = {"classification": kind}
        with pytest.raises(HTTPException):
            h.request_reversal(row["quote_id"], item.id, ctx, db)
    request.assert_not_called()
    item.payload["finding"] = {"classification": "unpaid"}
    assert h.request_reversal(row["quote_id"], item.id, ctx, db)["status"] == "pending_approval"
    request.assert_called_once()
