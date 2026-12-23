from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from routers import settlement_history as h


@pytest.fixture
def case(monkeypatch):
    user, company, review, quote, payment = [uuid4() for _ in range(5)]
    ctx = SimpleNamespace(company_id=company, user=SimpleNamespace(id=user))
    row = dict(quote_id=quote, linked_quote=str(quote), payment_id=payment, reference="TEST",
               quote_status="settled", payment_status="SUCCEEDED", current_balance=0,
               loan_status="completed", amount="2400.00", recorded_amount="2400.00", adjustment=None)
    item = SimpleNamespace(id=review, company_id=company, requested_by_user_id=user,
                           decided_by_user_id=user, status="approved",
                           payload={"finding": {"classification": "unpaid"}, "source": h.snapshot(row),
                                    "requester_decision": {"outcome": "unpaid"}})
    data = dict(as_of="2026-12-23", loan={"balance": 2784}, journal="TEST", lines=[],
                days=[{"issues": [], "projected": -100}], warnings=["Locked"])
    monkeypatch.setenv("LOANHUB_REVERSAL_APPROVAL_ONLY", f"{company}:{user}:{review}:{quote}:{payment}:TEST:2400.00")
    monkeypatch.setattr(h, "locked", lambda *args: (row, item))
    monkeypatch.setattr(h, "preview", lambda *args: data)
    monkeypatch.setattr(h, "require_tenant_roles", MagicMock())
    monkeypatch.setattr(h, "request_payment_adjustment", MagicMock(side_effect=AssertionError))
    request = h.ApprovalOnly(version=h.projection_version(item, data), reason="Review of evidence",
                             evidence="Report 123", reviewed=True)
    return ctx, row, item, request, data


def test_once_only_and_no_adjustment(case):
    ctx, row, item, request, data = case
    db = MagicMock()
    args = row["quote_id"], item.id, request, ctx, db
    before = dict(item.payload)
    record = h.approve_only(*args)
    h.require_tenant_roles.assert_called_once_with(ctx, h.COMPANY_MANAGEMENT_ROLES)
    assert record["approved_by"] == str(ctx.user.id)
    assert item.payload == {**before, "reversal_approval": record}
    assert item.status == "approved" and row["current_balance"] == 0
    with pytest.raises(HTTPException):
        h.approve_only(*args)
    with pytest.raises(HTTPException):
        h.request_reversal(row["quote_id"], item.id, ctx, db)
    h.request_payment_adjustment.assert_not_called()
    db.commit.assert_called_once()
    db.add.assert_not_called()


@pytest.mark.parametrize("change", ["disabled", "other_user", "tenant", "revision", "quote", "payment",
                                    "loan", "amount", "adjustment", "outcome", "stale", "gap", "pending"])
def test_rejects_changes(case, monkeypatch, change):
    ctx, row, item, request, data = case
    old_id = item.id
    if change == "disabled":
        monkeypatch.delenv("LOANHUB_REVERSAL_APPROVAL_ONLY")
    elif change == "other_user":
        ctx.user.id = uuid4()
    elif change == "tenant":
        ctx.company_id = uuid4()
    elif change == "revision":
        item.id = uuid4()
    elif change == "quote":
        row["quote_id"] = uuid4()
    elif change == "payment":
        row["payment_id"] = uuid4()
    elif change == "loan":
        row["reference"] = "OTHER"
    elif change == "amount":
        row["amount"] = row["recorded_amount"] = "100.00"
    elif change == "adjustment":
        row["adjustment"] = "pending_approval"
    elif change == "outcome":
        item.payload["requester_decision"]["outcome"] = "verified"
    elif change == "stale":
        data["days"][0]["projected"] = -200
    elif change == "gap":
        data["days"][0]["issues"] = ["Missing carry"]
        request.version = h.projection_version(item, data)
    elif change == "pending":
        item.status = "pending"
    db = MagicMock()
    with pytest.raises(HTTPException):
        h.approve_only(row["quote_id"], old_id, request, ctx, db)
    assert "reversal_approval" not in item.payload
    db.commit.assert_not_called()


def test_no_execution_input(case):
    with pytest.raises(ValidationError):
        h.ApprovalOnly(**case[3].model_dump(), execute=True)
