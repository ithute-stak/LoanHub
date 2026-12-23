from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from routers import settlement_history as h
from services import single_settlement_reversal as s


@pytest.fixture
def case(monkeypatch):
    company, branch, user, review, loan, quote, payment = [uuid4() for _ in range(7)]
    day = date(2026, 11, 6)
    amount = Decimal("2400.00")
    ctx = NS(company_id=company, user=NS(id=user), is_platform_admin=False,
             staff=NS(is_active=True, company_id=company, user_id=user))
    row = dict(quote_id=quote, linked_quote=str(quote), loan_id=loan, branch_id=branch,
               payment_id=payment, reference="EXAMPLE", journal="JRN", quote_status="settled",
               payment_status="SUCCEEDED", loan_status="completed", current_balance=0, amount=amount,
               recorded_amount=amount, balance_before=Decimal("2784.00"), adjustment=None,
               posted=datetime(2026, 11, 6))
    approval = dict(mode="approval_only", approved_by=str(user), approved_at="stamp", version="previous",
                    payment_id=str(payment), review_id=str(review), amount="2400.00", reviewed=True,
                    projected_balance="2784.00", reference="EXAMPLE", journal="JRN")
    item = NS(id=review, company_id=company, branch_id=branch, requested_by_user_id=user,
              resource_id=str(quote), decided_by_user_id=user, status="approved",
              payload=dict(source=h.snapshot(row), finding=dict(classification="unpaid"),
                           requester_decision=dict(outcome="unpaid"), reversal_approval=approval))
    monkeypatch.setenv("LOANHUB_SINGLE_REVERSAL",
                       f"{company}|{branch}|{user}|{review}|{loan}|EXAMPLE|{quote}|{payment}|2400.00|2784.00|{day}|previous|stamp")
    days = [dict(date=day+timedelta(days=n), status="auto_submitted" if n<47 else "open",
                 opening=2400 if n else 0, new_opening=0, new_incoming=0, outgoing=0,
                 closing=2400, projected=0, issues=[], declared=None) for n in range(48)]
    result = dict(days=days, as_of=days[-1]["date"], journal="JRN", warnings=[], lines=[], loan=dict(balance=2784))
    request = h.ExecuteSingle(confirmation="REVERSE EXAMPLE 2400.00", reason="Evidence checked",
                              acknowledge=True, version=h.projection_version(item, result))
    return ctx, row, item, result, request


@pytest.mark.parametrize("change", ["disabled", "company", "user", "branch_id", "quote_id", "payment_id",
                                    "loan_id", "reference", "amount", "adjustment", "record", "replay", "inactive"])
def test_single_scope(case, monkeypatch, change):
    ctx, row, item, _, _ = case
    assert s.permitted(ctx, item, row)
    if change == "disabled":
        monkeypatch.delenv("LOANHUB_SINGLE_REVERSAL")
    elif change == "company":
        ctx.company_id = uuid4()
    elif change == "user":
        ctx.user.id = uuid4()
    elif change == "inactive":
        ctx.staff.is_active = False
    elif change == "record":
        item.payload["reversal_approval"]["version"] = "changed"
    elif change == "replay":
        item.payload["reversal_execution"] = {}
    else:
        row[change] = "different"
    assert not s.permitted(ctx, item, row)


@pytest.mark.parametrize("change", ["stale", "typed", "declared", "reviewed", "gap", "failure", "ok"])
def test_transaction(case, monkeypatch, change):
    ctx, row, item, result, request = case
    books = [NS(id=uuid4(), business_date=d["date"], status=s.TreasuryDayStatus(d["status"]),
                opening_balance=d["opening"], total_money_in=2400 if not n else 0,
                total_money_out=0, expected_closing_balance=2400, notes=None)
             for n, d in enumerate(result["days"])]
    sources = {b.id: NS(id=uuid4(), amount=b.opening_balance) for b in books}
    db = MagicMock()
    db.get.return_value = NS(id=row["payment_id"], company_id=ctx.company_id, loan_id=row["loan_id"],
                             payment_method=s.PaymentMethod.CASH, amount=row["amount"], currency="LSL",
                             status=s.PaymentStatus.SUCCEEDED)
    db.query.return_value.filter_by.return_value.first.return_value = None
    db.execute.return_value.scalar_one.return_value = 2784
    monkeypatch.setattr(h, "require_tenant_roles", MagicMock())
    monkeypatch.setattr(h, "locked", lambda *args: (row, item))
    monkeypatch.setattr(s, "lock_books", lambda *args: (books, sources))
    monkeypatch.setattr(h, "preview", lambda *args: result)
    monkeypatch.setattr(s, "enqueue_webhook", MagicMock())

    def reverse(*args):
        assert books[0].status == s.TreasuryDayStatus.REOPENED
        # A pending void is invisible to aggregate queries until flushed.
        db.flush.reset_mock()

    def recalc(db, book):
        if book is books[0]:
            db.flush.assert_called()
            assert book.status == s.TreasuryDayStatus.REOPENED
            book.total_money_in = 0
        if change == "failure" and book is books[20]:
            raise HTTPException(409, "injected failure")
        book.opening_balance = book.expected_closing_balance = sources[book.id].amount

    monkeypatch.setattr(s, "_reverse_cash_settlement", MagicMock(side_effect=reverse))
    monkeypatch.setattr(s, "recalculate_daily_ledger", recalc)
    if change == "typed":
        request.confirmation = "REVERSE OTHER 2400.00"
    if change == "stale":
        result["days"][-1]["projected"] = 100
    if change == "declared":
        result["days"][2]["declared"] = 0
    if change == "reviewed":
        result["days"][3]["status"] = "reviewed"
    if change == "gap":
        result["days"][4]["issues"] = ["missing"]
    args = row["quote_id"], item.id, request, ctx, db
    if change != "ok":
        with pytest.raises(HTTPException):
            h.execute_single(*args)
        db.rollback.assert_called_once()
        db.commit.assert_not_called()
        if change != "failure":
            s._reverse_cash_settlement.assert_not_called()
        return
    assert h.execute_single(*args)["status"] == "completed"
    assert all(b.expected_closing_balance == 0 for b in books)
    assert books[0].status == s.TreasuryDayStatus.AUTO_SUBMITTED
    assert books[-1].status == s.TreasuryDayStatus.OPEN
    assert len(item.payload["reversal_execution"]["days"]) == 48
    db.commit.assert_called_once()
    with pytest.raises(HTTPException):
        h.execute_single(*args)
    s._reverse_cash_settlement.assert_called_once()


def test_no_implicit_confirmation(case):
    with pytest.raises(ValidationError):
        h.ExecuteSingle(**{**case[-1].model_dump(), "acknowledge": False})
