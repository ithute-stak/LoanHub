"""Draft, unmounted reviewer scope policy using LoanHub's existing context.

The caller must obtain context through get_user_context and resolve case scope
from trusted storage. This is not a route, persistence layer or release gate.
Revalidate membership in the transaction before any future decision write.
"""
from uuid import UUID

from fastapi import HTTPException

from core.access_control import TenantContext
from database.models.enums import CompanyStatus, UserRole


def require_historical_reviewer(
    context: TenantContext, *, company_id: UUID, branch_id: UUID | None,
    decision: bool = False,
) -> UUID:
    """Return authenticated reviewer identity, never a client-supplied ID."""
    denied = HTTPException(status_code=403, detail="Historical review not permitted")
    if (
        type(company_id) is not UUID or not company_id.int
        or (branch_id is not None and (type(branch_id) is not UUID or not branch_id.int))
        or type(decision) is not bool
        or context.user.is_active is not True
        or context.user.must_change_password is not False
        or type(context.user.id) is not UUID or not context.user.id.int
    ):
        raise denied
    if context.staff is None:
        if (
            context.company_id is None and context.branch_id is None
            and context.company is None
            and (context.user.role is UserRole.PLATFORM_COMPLIANCE
                 or (context.user.role is UserRole.PLATFORM_AUDITOR and not decision))
        ):
            return context.user.id
        raise denied
    staff = context.staff
    if (
        context.is_platform_admin or staff.is_active is not True
        or staff.user_id != context.user.id
        or staff.company_id != company_id or context.company_id != company_id
        or context.company is None or context.company.id != company_id
        or context.company.is_active is not True
        or context.company.status is not CompanyStatus.APPROVED
        or staff.branch_id != context.branch_id
    ):
        raise denied
    if staff.role not in {
        UserRole.COMPANY_OWNER, UserRole.COMPANY_OWNER_COPY, UserRole.COMPANY_ADMIN,
        UserRole.COMPLIANCE_OFFICER, UserRole.DATA_PROTECTION_OFFICER,
        UserRole.AUDITOR,
    }:
        raise denied
    if decision and staff.role in {UserRole.AUDITOR, UserRole.DATA_PROTECTION_OFFICER}:
        raise denied
    # Explicit scope even for management roles; a branch-scoped reviewer
    # cannot see a different or unknown branch.
    if staff.branch_id is not None and staff.branch_id != branch_id:
        raise denied
    return context.user.id
