from datetime import date
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from database.models.enums import UserRole
from routers import expense_management as api
from services import branch_cash_review as cash


@pytest.fixture
def branch(monkeypatch):
    b, c, u = uuid4(), uuid4(), uuid4()
    monkeypatch.setenv("LOANHUB_CASH_RECONCILIATION_BRANCH_ID", str(b))
    role = UserRole.BRANCH_MANAGER
    ctx = NS(is_platform_admin=False, company_id=c, branch_id=b, user=NS(id=u), role=role,
             staff=NS(company_id=c, user_id=u, role=role, is_active=True))
    db = MagicMock()
    db.get.return_value = NS(company_id=c, is_active=True, id=b, name="Test")
    db.query.return_value.filter_by.return_value.one_or_none.return_value = NS(
        currency="LSL", timezone="Africa/Maseru", enforce_branch_cash_controls_enabled=False)
    ledger = NS(id=uuid4(), expected_closing_balance=Decimal("-7.00"), status="auto_submitted")
    db.query.return_value.filter_by.return_value.with_for_update.return_value.one_or_none.return_value = ledger
    return db, ctx, b, ledger


def evidence(**kwargs):
    fields = dict(day=date(2025, 1, 1), kind="cash_count", reference="abc  456",
                  notes="Signed paper record", amount="0", expected_close="-7.00")
    return cash.Evidence(**{**fields, **kwargs})


@pytest.mark.parametrize("change", ["branch", "company", "staff", "platform", "inactive", "disabled", "outsider"])
def test_scope(branch, change, monkeypatch):
    db, ctx, b, _ = branch
    if change == "branch":
        ctx.branch_id = uuid4()
    if change == "company":
        db.get.return_value.company_id = uuid4()
    if change == "staff":
        ctx.staff.user_id = uuid4()
    if change == "platform":
        ctx.is_platform_admin = True
    if change == "inactive":
        ctx.staff.is_active = False
    if change == "disabled":
        monkeypatch.delenv("LOANHUB_CASH_RECONCILIATION_BRANCH_ID")
    if change == "outsider":
        b = uuid4()
    with pytest.raises(HTTPException):
        cash.report(db, ctx, b)
    db.execute.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize("data", [dict(amount="-1"), dict(amount="0.001"), dict(kind="opening_adjustment"),
                                  dict(reference="  "), dict(post=True), dict(amount="NaN")])
def test_invalid(data):
    with pytest.raises(ValidationError):
        evidence(**data)


@pytest.mark.parametrize("data", [dict(kind="bank_withdrawal"), dict(day=date.max), dict(expected_close=3)])
def test_reject_invalid_or_stale_capture(branch, data):
    db, ctx, b, _ = branch
    with pytest.raises(HTTPException):
        api.capture_cash_evidence(b, evidence(**data), db, ctx)
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_count_on_locked_day_is_only_evidence(branch):
    db, ctx, b, ledger = branch
    before = vars(ledger).copy()
    result = api.capture_cash_evidence(b, evidence(), db, ctx)
    db.add.assert_called_once()
    row = db.add.call_args.args[0]
    assert isinstance(row, cash.ApprovalRequest) and row.status == "evidence_recorded"
    assert row.company_id == ctx.company_id and row.branch_id == b
    assert row.idempotency_key.endswith(":ABC456") and row.resource_id == str(ledger.id)
    assert result["own"] and result["amount"] == "0" and vars(ledger) == before


def test_read_only_role(branch):
    db, ctx, b, _ = branch
    ctx.staff.role = ctx.role = UserRole.AUDITOR
    with pytest.raises(HTTPException):
        api.capture_cash_evidence(b, evidence(), db, ctx)
    db.add.assert_not_called()


def test_review_separation_and_replay(branch):
    db, ctx, b, _ = branch
    row = NS(id=uuid4(), payload={}, created_at=None, requested_by_user_id=ctx.user.id,
             status="evidence_recorded")
    query = db.query.return_value.filter_by.return_value.filter_by.return_value
    query.with_for_update.return_value.one_or_none.return_value = row
    decision = cash.Decision(outcome="disputed", reason="Missing supporting slip")
    with pytest.raises(HTTPException):
        api.check_cash_evidence(b, row.id, decision, db, ctx)
    row.requested_by_user_id = uuid4()
    api.check_cash_evidence(b, row.id, decision, db, ctx)
    assert row.status == "evidence_disputed" and row.decided_by_user_id == ctx.user.id
    with pytest.raises(HTTPException):
        api.check_cash_evidence(b, row.id, decision, db, ctx)
    db.commit.assert_called_once()
