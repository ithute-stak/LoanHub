from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from core import access_control as access
from database.models.enums import CompanyStatus, UserRole
from database.schemas.company_staff import CompanyStaffAccountCreate
from routers import company, company_staff, loan_settings, origination, cdas_api
from routers.workspace_office_governance import _is_company_owner
from utils.payment_dates import resolve_payment_date

COPY = UserRole.COMPANY_OWNER_COPY


def tenant(role=COPY):
    return access.TenantContext(
        user=SimpleNamespace(id=uuid4(), role=UserRole.COMPANY_ADMIN),
        staff=SimpleNamespace(role=role), company=None, company_id=uuid4(),
        branch_id=None, is_platform_admin=False,
    )


def test_company_wide_role_is_assignable_and_audited_distinctly():
    account = CompanyStaffAccountCreate(
        role="company_owner_copy", phone="50000000", password="test-only",
        first_name="Test", last_name="Staff",
    )
    assert account.role is COPY
    assert COPY in company_staff.ALLOWED_STAFF_ROLES
    assert COPY not in access.PLATFORM_ROLES
    assert tenant().role.value == "company_owner_copy"
    with pytest.raises(HTTPException) as exc:
        company_staff.validate_branch(None, uuid4(), uuid4(), COPY)
    assert exc.value.status_code == 400


def test_delegated_operations_and_owner_oversight():
    ctx = tenant()
    for roles in (access.COMPANY_MANAGEMENT_ROLES, access.BRANCH_MANAGEMENT_ROLES,
                  access.LENDING_ROLES, access.FINANCE_ROLES, access.COLLECTIONS_ROLES,
                  access.CASHIER_ROLES, access.HR_ROLES, access.PERFORMANCE_ROLES,
                  access.TRANSPARENCY_ROLES, origination.CONTRACT_SIGN_ROLES):
        access.require_tenant_roles(ctx, roles)
    assert _is_company_owner(ctx)
    assert _is_company_owner(tenant(UserRole.COMPANY_OWNER))
    assert not _is_company_owner(tenant(UserRole.LOAN_OFFICER))
    yesterday = date(2026, 12, 13)
    assert resolve_payment_date(ctx.role, yesterday, today=date(2026, 12, 14)) == yesterday


@pytest.mark.parametrize("operation", [
    lambda c: company.assert_can_manage_company(c, c.company_id),
    lambda c: company_staff.assign_existing_user(None, db=None, context=c),
    lambda c: company_staff.create_staff_account(None, db=None, context=c),
    lambda c: loan_settings.get_loan_settings(db=None, context=c),
    lambda c: loan_settings.update_loan_settings(None, db=None, context=c),
    lambda c: origination.put_policy(None, db=None, context=c),
    lambda c: cdas_api.get_cdas_configuration(db=None, context=c),
    lambda c: cdas_api.switch_cdas_environment(None, db=None, context=c),
    lambda c: access.assert_company_scope(c, uuid4()),
])
def test_active_copy_cannot_use_admin_default_or_cross_companies(operation):
    with pytest.raises(HTTPException) as exc:
        operation(tenant())
    assert exc.value.status_code == 403


def test_owner_and_admin_keep_configuration_access():
    for role in (UserRole.COMPANY_OWNER, UserRole.COMPANY_ADMIN):
        ctx = tenant(role)
        company.assert_can_manage_company(ctx, ctx.company_id)
        access.require_tenant_roles(ctx, access.COMPANY_CONFIGURATION_ROLES)
        access.guard_company_configuration(ctx)


def test_copy_cannot_select_an_unassigned_owner_role():
    db = MagicMock()
    staff = SimpleNamespace(role=COPY, company_id=uuid4(), branch_id=None, is_primary=True,
                            company=SimpleNamespace(status=CompanyStatus.APPROVED, is_active=True))
    db.query.return_value.options.return_value.filter.return_value.order_by.return_value.all.return_value = [staff]
    user = SimpleNamespace(id=uuid4(), role=COPY)
    assert access.resolve_tenant_context(db, user, x_active_role=COPY.value).role == COPY
    with pytest.raises(HTTPException) as exc:
        access.resolve_tenant_context(db, user, x_active_role="company_owner")
    assert exc.value.status_code == 403
