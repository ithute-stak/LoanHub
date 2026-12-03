from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from core.access_control import TenantContext
from database.models.enums import CompanyStatus, UserRole
from services.historical_identity_reviewer import require_historical_reviewer


def fixture(role=UserRole.COMPLIANCE_OFFICER):
    uid, cid, bid = uuid4(), uuid4(), uuid4()
    user = SimpleNamespace(id=uid, is_active=True, must_change_password=False, role=role)
    staff = SimpleNamespace(user_id=uid, company_id=cid, branch_id=bid,
                            role=role, is_active=True)
    company = SimpleNamespace(id=cid, status=CompanyStatus.APPROVED, is_active=True)
    return TenantContext(user, staff, company, cid, bid, False)


def check(ctx, **updates):
    args = dict(company_id=ctx.company_id, branch_id=ctx.branch_id)
    args.update(updates)
    return require_historical_reviewer(ctx, **args)


def deny(ctx, **updates):
    with pytest.raises(HTTPException) as err:
        check(ctx, **updates)
    assert err.value.status_code == 403


def test_active_reviewer_and_tenant_branch_isolation():
    ctx = fixture()
    assert check(ctx, decision=True) == ctx.user.id
    deny(ctx, company_id=uuid4())
    deny(ctx, branch_id=uuid4())
    deny(ctx, branch_id=None)


def test_inactive_or_mismatched_membership_rejected():
    ctx = fixture()
    ctx.staff.is_active = False
    deny(ctx)
    ctx = fixture()
    ctx.staff.user_id = uuid4()
    deny(ctx)
    ctx = fixture()
    ctx.user.is_active = False
    deny(ctx)
    ctx = fixture()
    ctx.user.must_change_password = True
    deny(ctx)
    ctx = fixture()
    ctx.company.is_active = False
    deny(ctx)


def test_explicit_role_policy_and_read_only_reviewers():
    for role in (UserRole.LOAN_OFFICER, UserRole.BORROWER):
        deny(fixture(role))
    for role in (UserRole.AUDITOR, UserRole.DATA_PROTECTION_OFFICER):
        ctx = fixture(role)
        assert check(ctx) == ctx.user.id
        deny(ctx, decision=True)


def test_platform_auditor_cannot_decide_and_admin_not_implicit_reviewer():
    for role in (UserRole.PLATFORM_AUDITOR, UserRole.PLATFORM_COMPLIANCE,
                 UserRole.SUPERADMIN, UserRole.PLATFORM_ADMIN):
        user = SimpleNamespace(id=uuid4(), role=role, is_active=True,
                               must_change_password=False)
        ctx = TenantContext(user, None, None, None, None, role is UserRole.SUPERADMIN)
        cid = uuid4()
        if role in (UserRole.PLATFORM_AUDITOR, UserRole.PLATFORM_COMPLIANCE):
            assert check(ctx, company_id=cid) == user.id
        else:
            deny(ctx, company_id=cid)
        if role is UserRole.PLATFORM_COMPLIANCE:
            assert check(ctx, company_id=cid, decision=True) == user.id
        else:
            deny(ctx, company_id=cid, decision=True)
