from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from routers import auth
from database.models.enums import UserRole


@pytest.fixture
def context(monkeypatch):
    user_id, company_id, branch_id = uuid4(), uuid4(), uuid4()
    user = SimpleNamespace(id=user_id, role=UserRole.COMPANY_OWNER,
                           is_active=True, is_verified=False,
                           must_change_password=False)
    claims = {"user_id": str(user_id), "token_type": "access",
              "session_jti": "active-session"}
    monkeypatch.setattr(auth, "decode_token", lambda token: claims)
    membership = SimpleNamespace(role=UserRole.COMPANY_OWNER, branch_id=None)
    db = MagicMock()
    session, members, branch = MagicMock(), MagicMock(), MagicMock()
    session.filter.return_value.first.return_value = (uuid4(),)
    members.join.return_value.filter.return_value.limit.return_value.all.return_value = [membership]
    branch.filter.return_value.first.return_value = (branch_id,)
    db.query.side_effect = [session, members, branch]
    return SimpleNamespace(user=user, company=company_id, branch_id=branch_id,
                           claims=claims, membership=membership, db=db,
                           session=session, members=members, branch=branch)


def call(c):
    return auth.staff_company_context(c.company, c.user, "signed-token", c.db)


def test_active_owner_authorized_without_changing_kyc(context):
    import json
    result = call(context)
    assert json.loads(result.body) == {
        "user_id": str(context.user.id), "company_id": str(context.company),
        "role": UserRole.COMPANY_OWNER.value, "branch_id": None,
        "staff_authorized": True,
    }
    assert result.headers["cache-control"] == "no-store"
    assert context.user.is_verified is False
    context.db.commit.assert_not_called()


@pytest.mark.parametrize("change", ["refresh", "missing_session", "impersonated", "wrong_user"])
def test_invalid_claims_rejected(context, change):
    if change == "refresh":
        context.claims["token_type"] = "refresh"
    elif change == "missing_session":
        context.claims.pop("session_jti")
    elif change == "impersonated":
        context.claims["impersonated_by"] = str(uuid4())
    else:
        context.claims["user_id"] = str(uuid4())
    with pytest.raises(HTTPException) as error:
        call(context)
    assert error.value.status_code == 401
    context.db.query.assert_not_called()


@pytest.mark.parametrize("field,value", [
    ("is_active", False), ("must_change_password", True),
    ("role", UserRole.BORROWER), ("role", UserRole.SUPERADMIN),
])
def test_ineligible_account(context, field, value):
    setattr(context.user, field, value)
    with pytest.raises(HTTPException) as error:
        call(context)
    assert error.value.status_code == 403
    context.db.query.assert_not_called()


def test_missing_live_session_rejected(context):
    context.session.filter.return_value.first.return_value = None
    with pytest.raises(HTTPException) as error:
        call(context)
    assert error.value.status_code == 401


@pytest.mark.parametrize("count", [0, 2])
def test_missing_or_ambiguous_membership(context, count):
    context.members.join.return_value.filter.return_value.limit.return_value.all.return_value = [context.membership] * count
    with pytest.raises(HTTPException) as error:
        call(context)
    assert error.value.status_code == 403


def test_branch_staff_requires_branch(context):
    context.user.role = context.membership.role = UserRole.LOAN_OFFICER
    with pytest.raises(HTTPException) as error:
        call(context)
    assert error.value.status_code == 403


@pytest.mark.parametrize("eligible", [True, False])
def test_branch_eligibility(context, eligible):
    context.user.role = context.membership.role = UserRole.LOAN_OFFICER
    context.membership.branch_id = context.branch_id
    context.branch.filter.return_value.first.return_value = (context.branch_id,) if eligible else None
    if eligible:
        import json
        assert json.loads(call(context).body)["branch_id"] == str(context.branch_id)
    else:
        with pytest.raises(HTTPException) as error:
            call(context)
        assert error.value.status_code == 403
