from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from core.access_control import TenantContext
from database.models.enums import CompanyStatus, UserRole
from services.historical_identity_case_lookup import lookup_historical_capture


def setup(role=UserRole.COMPLIANCE_OFFICER):
    uid, cid, bid = uuid4(), uuid4(), uuid4()
    user = SimpleNamespace(id=uid, role=role, is_active=True, must_change_password=False)
    staff = SimpleNamespace(user_id=uid, company_id=cid, branch_id=bid,
                            role=role, is_active=True)
    company = SimpleNamespace(id=cid, status=CompanyStatus.APPROVED, is_active=True)
    ctx = TenantContext(user, staff, company, cid, bid, False)
    db = Mock()
    db.get_bind.return_value.dialect.name = "postgresql"
    db.in_transaction.return_value = True
    mode, scope, evidence = Mock(), Mock(), Mock()
    mode.scalar_one.return_value = "on"
    scope.one_or_none.return_value = (cid, bid)
    evidence.one_or_none.return_value = (True, False, False, True, True)
    db.execute.side_effect = [mode, scope, evidence]
    return ctx, db, mode, scope, evidence


def test_minimal_evidence_and_scoped_queries():
    ctx, db, *_ = setup()
    ref = uuid4()
    result = lookup_historical_capture(db, ctx, ref)
    assert asdict(result) == dict(capture_ref=ref, has_national_id=True,
        has_passport=False, has_borrower_link=False, has_company_account_link=True,
        has_loan_link=True, registration_enabled=False, automatic_repair_allowed=False)
    scope, evidence = [str(call.args[0].compile(dialect=postgresql.dialect()))
                       for call in db.execute.call_args_list[1:]]
    assert "company_id" in scope and "branch_id" in scope
    assert "company_id" in evidence and "branch_id" in evidence
    assert "banking_info" not in evidence and "borrowed_amount" not in evidence
    assert "btrim" in evidence


@pytest.mark.parametrize("kind", ["company", "branch", "role", "missing"])
def test_denied_or_missing_case_never_fetches_evidence(kind):
    ctx, db, _, scope, _ = setup(
        UserRole.LOAN_OFFICER if kind == "role" else UserRole.COMPLIANCE_OFFICER)
    if kind == "company":
        scope.one_or_none.return_value = (uuid4(), ctx.branch_id)
    elif kind == "branch":
        scope.one_or_none.return_value = (ctx.company_id, uuid4())
    elif kind == "missing":
        scope.one_or_none.return_value = None
    with pytest.raises(HTTPException) as err:
        lookup_historical_capture(db, ctx, uuid4())
    assert err.value.status_code == 404
    assert err.value.detail == "Historical case unavailable"
    assert db.execute.call_count == 2


def test_requires_read_only_transaction():
    ctx, db, mode, *_ = setup()
    mode.scalar_one.return_value = "off"
    with pytest.raises(RuntimeError, match="Read-only"):
        lookup_historical_capture(db, ctx, uuid4())
    assert db.execute.call_count == 1
