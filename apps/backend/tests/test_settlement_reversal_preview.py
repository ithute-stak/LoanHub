from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response

from routers import settlement_history as router
from services import settlement_reversal_preview as service

POSTED = date(2026, 11, 6)
TODAY = date(2026, 12, 22)


def day(index, opening, receipts, out, **changes):
    row = dict(business_date=POSTED + timedelta(days=index), original_day=index == 0,
               opened=opening, opening_balance=opening, carried=opening,
               inflow=receipts, total_money_in=receipts, outflow=out, total_money_out=out,
               expected_closing_balance=opening + receipts - out, declared_closing_balance=None,
               status="auto_submitted")
    return {**row, **changes}


def instalments():
    states = [dict(id=str(n), is_superseded=False, paid_amount="0.00") for n in range(3)]
    original = dict(status="active", maturity_date="2027-01-20", balance="2784.00",
                    total_repayable="2784.00", amount_paid="0.00")
    return [dict(id=str(n), installment_number=n+1, original=original, states=states,
                 due_date=due, principal_due=principal, interest_due=928-principal,
                 fee_due=0, total_due=928)
            for n, (due, principal) in enumerate(zip(
                [date(2026, 11, 20), date(2026, 12, 20), date(2027, 1, 20)],
                map(Decimal, ["666.67", "666.67", "666.66"])))]


def test_full_projection_has_no_writes():
    db = MagicMock()
    rows = instalments()
    lines = [dict(id=1, entry_number="example", debit=d, credit=c)
             for d, c in [(2000, 0), (400, 0), (0, 2400)]]
    days = [day(0, Decimal("-108647.88"), Decimal("9201.77"), 2300)]
    days += [day(n, Decimal("-101746.11"), 0, 0) for n in range(1, 47)]
    db.execute.return_value.mappings.return_value.all.side_effect = [rows, lines, days]
    row = dict(quote_id=uuid4(), branch_id=uuid4(), payment_id=uuid4(), loan_id=uuid4(),
               balance_before=2784, amount=2400, rebate=384, posted=datetime(2026, 11, 6))
    result = service.preview(db, uuid4(), row, TODAY, False)
    assert result["loan"]["overdue"] == 1856
    assert [i["late"] for i in result["loan"]["instalments"]] == [32, 2, 0]
    assert result["days"][0]["new_incoming"] == Decimal("6801.77")
    assert result["days"][-1]["projected"] == Decimal("-104146.11")
    assert len(result["warnings"]) == 3
    assert all(str(call.args[0]).strip().startswith(("SELECT", "WITH")) for call in db.execute.call_args_list)
    assert not db.commit.called and not db.flush.called and not db.add.called


@pytest.mark.parametrize("change", [dict(carried=1), dict(total_money_in=999),
                                    dict(business_date=POSTED+timedelta(days=5))])
def test_stop_at_break(change):
    days = [day(0, 0, 2400, 0), day(1, 2400, 0, 0, **change), day(2, 2400, 0, 0)]
    result = service.reconcile(days, 2400, POSTED, POSTED+timedelta(days=2))
    assert result[1]["issues"] and result[2]["projected"] is None


def test_declared_count_is_preserved():
    days = [day(0, 0, 2400, 0, declared_closing_balance=2350), day(1, 2350, 100, 0)]
    result = service.reconcile(days, 2400, POSTED, POSTED+timedelta(days=1))
    assert result[0]["projected"] == 0 and result[0]["declared"] == 2350
    assert result[1]["projected"] == 2450


def test_missing_source_or_incomplete_snapshot():
    with pytest.raises(HTTPException):
        service.reconcile([], 2400, POSTED, TODAY)
    with pytest.raises(HTTPException):
        service.schedule(instalments()[:-1], 2784, TODAY)


@pytest.mark.parametrize("case", ["outside_scope", "stale", "paid", "unpaid"])
def test_scoped_read_only_route(monkeypatch, case):
    q, review = uuid4(), uuid4()
    ctx = SimpleNamespace(company_id=uuid4())
    row = dict(quote_id=q, linked_quote=str(q), quote_status="settled", payment_status="SUCCEEDED",
               loan_status="completed", current_balance=0, amount=2400, recorded_amount=2400, adjustment=None)
    item = SimpleNamespace(id=review, status="approved", payload={
        "source": router.snapshot(row), "finding": {"classification": "unpaid"},
        "requester_decision": {"outcome": "verified" if case == "paid" else "unpaid"}})
    db = MagicMock()
    roles, source, history, preview = MagicMock(), MagicMock(), MagicMock(), MagicMock()
    source.return_value = [] if case == "outside_scope" else [row]
    history.return_value.first.return_value = item
    for name, stub in [("require_tenant_roles", roles), ("source", source),
                       ("history", history), ("preview", preview)]:
        monkeypatch.setattr(router, name, stub)
    response = Response()
    if case == "unpaid":
        router.reversal_preview(q, review, response, ctx, db)
        assert preview.call_args.args[-1] is False
        assert "no-store" in response.headers["Cache-Control"]
    else:
        with pytest.raises(HTTPException):
            router.reversal_preview(q, uuid4() if case == "stale" else review, response, ctx, db)
        preview.assert_not_called()
    roles.assert_called_once_with(ctx, router.COMPANY_MANAGEMENT_ROLES)
    source.assert_called_once_with(db, ctx, q, lock=False)
    db.commit.assert_not_called()
