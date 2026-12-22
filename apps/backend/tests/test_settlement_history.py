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


@pytest.mark.parametrize("role", ["next_operator", "next_approver", "next_disburser"])
def test_linked_staff_cannot_decide(role):
    actor = uuid4()
    assert not h.independent({**case(), role: actor}, SimpleNamespace(requested_by_user_id=uuid4()), actor)


@pytest.mark.parametrize("cash,expected", [
    ("2500.00", "700.00"), ("1800.00", "0.00"), ("1500.00", "-300.00"), (None, None),
])
def test_replacement_cash_difference(cash, expected):
    from decimal import Decimal
    row = dict(recorded_amount=Decimal("1800.00"), proof_uses=17, next_id=uuid4(),
               cash_out=Decimal(cash) if cash else None)
    assert h.detection(row) == {"candidate": True, "reused": True, "difference": expected}
    assert h.detection({"proof_uses": 1}) == {"candidate": False, "reused": False, "difference": None}


def test_previous_review_compatible_and_new_review_binds_payout():
    original = case()
    old = SimpleNamespace(payload={"source": h.snapshot(original)})
    row = dict(original, premature=True, next_id=uuid4(), cash_out=None)
    assert h.source_matches(row, old)
    assert not h.source_matches(dict(row, amount="0"), old)
    new = SimpleNamespace(payload={"source": h.snapshot(row)})
    assert not h.source_matches(dict(row, cash_out="400"), new)
    assert not h.source_matches(dict(row, next_id=uuid4()), new)


def test_branch_scope_applies_to_detection_and_locked_lookup():
    db = MagicMock()
    ctx = SimpleNamespace(role="restricted", company_id=uuid4(), branch_id=uuid4(), is_platform_admin=False)
    quote = uuid4()
    h.source(db, ctx, quote)
    statement, bindings = db.execute.call_args.args
    assert bindings == {"branch": ctx.branch_id, "company": ctx.company_id, "quote": quote}
    for alias in ("l", "original", "later", "n", "a"):
        assert f"{alias}.branch_id=:branch" in str(statement)
    assert "FOR UPDATE OF p, q, l" in str(statement)


def test_queue_keeps_detection_advisory_and_staff_private(monkeypatch):
    row = dict(case(), next_id=uuid4(), next_operator=uuid4(), proof_uses=17,
               next_status="approved", cash_out=None, premature=False)
    ctx = SimpleNamespace(user=SimpleNamespace(id=row["next_operator"]), role="restricted")
    db = MagicMock()
    monkeypatch.setattr(h, "source", lambda *_: [row])
    monkeypatch.setattr(h, "history", lambda *_: SimpleNamespace(all=lambda: []))
    result, = h.queue(ctx, db)
    assert result["candidate"] and result["reused"] and not result["can_check"]
    assert not result["history"] and result["difference"] is None
    assert not set(h.STAFF).intersection(result)
    db.commit.assert_not_called()


def configured_review(monkeypatch):
    row = case()
    user = row["poster"]
    item = SimpleNamespace(id=uuid4(), company_id=uuid4(), requested_by_user_id=user,
                           action_type=h.ACTION, resource_type=h.RESOURCE, status="pending",
                           payload={"source": h.snapshot(row), "finding": {"classification": "investigating"}})
    monkeypatch.setenv("LOANHUB_HISTORICAL_REVIEW_GRANT", f"{item.company_id}:{user}:{item.id}")
    monkeypatch.setattr(h, "locked", lambda *_: (row, item))
    ctx = SimpleNamespace(user=SimpleNamespace(id=user), company_id=item.company_id)
    return row, item, ctx


@pytest.mark.parametrize("change", ["company_id", "requested_by_user_id", "id", "action_type",
                                    "resource_type", "status", "disabled", "malformed"])
def test_requester_exception_is_pinned(monkeypatch, change):
    row, item, ctx = configured_review(monkeypatch)
    assert h.requester_allowed(item, ctx.user.id)
    if change in ("disabled", "malformed"):
        monkeypatch.setenv("LOANHUB_HISTORICAL_REVIEW_GRANT", "" if change == "disabled" else "bad:bad:*")
    else:
        setattr(item, change, uuid4())
    assert not h.requester_allowed(item, ctx.user.id)
    with pytest.raises(HTTPException):
        h.decision(row["quote_id"], item.id, h.Decision(approve=False, reason="Needs revision",
                   evidence="Book 123"), ctx, MagicMock())


@pytest.mark.parametrize("approve", [True, False])
def test_requester_decision_once_only_no_money(monkeypatch, approve):
    row, item, ctx = configured_review(monkeypatch)
    db = MagicMock()
    adjust = MagicMock()
    monkeypatch.setattr(h, "request_payment_adjustment", adjust)
    data = h.Decision(approve=approve, outcome="unpaid" if approve else None,
                      reason="Checked the original book", evidence="Sheet 123")
    h.decision(row["quote_id"], item.id, data, ctx, db)
    assert item.status == ("approved" if approve else "rejected")
    assert item.payload["finding"]["classification"] == "investigating"
    assert item.payload["requester_decision"] == data.model_dump(mode="json")
    assert item.decided_by_user_id == ctx.user.id and item.decided_at
    with pytest.raises(HTTPException):
        h.decision(row["quote_id"], item.id, data, ctx, db)
    monkeypatch.setattr(h, "require_tenant_roles", lambda *_: None)
    item.payload["finding"]["classification"] = "unpaid"
    with pytest.raises(HTTPException):
        h.request_reversal(row["quote_id"], item.id, ctx, db)
    adjust.assert_not_called()
    db.commit.assert_called_once()


def test_requester_confirmation_requires_current_records_and_outcome(monkeypatch):
    row, item, ctx = configured_review(monkeypatch)
    db = MagicMock()
    for outcome in (None, "verified", "different_date", "unpaid"):
        if outcome == "unpaid":
            row["later_open"] += 1
        with pytest.raises(HTTPException):
            h.decision(row["quote_id"], item.id, h.Decision(approve=True, outcome=outcome,
                       reason="Checked the ledger", evidence="Sheet 234"), ctx, db)
    assert item.status == "pending"
    db.commit.assert_not_called()
