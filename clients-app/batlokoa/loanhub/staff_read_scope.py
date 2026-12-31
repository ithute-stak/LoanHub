"""Supplemental policy for verified, advisory lending reads only.

Mirror LoanHub's lending and management roles, not its write permissions.
The original command authorization and every financial release gate remain
independent. This helper cannot authorize a registration or a configuration.
"""
from uuid import UUID

from backend.app.staff_authorization import StaffAccessDenied, VerifiedStaffIdentity

READ_MANAGERS = frozenset({"COMPANY_OWNER", "COMPANY_OWNER_COPY", "COMPANY_ADMIN"})
READ_ROLES = READ_MANAGERS | {"BRANCH_MANAGER", "LOAN_OFFICER", "CREDIT_ANALYST"}


def require_staff_read_scope(staff, *, expected_company_id, branch_id=None):
    if (not isinstance(staff, VerifiedStaffIdentity)
            or staff.active is not True
            or not isinstance(expected_company_id, UUID) or not expected_company_id.int
            or staff.company_id != expected_company_id or not staff.user_id.int
            or staff.role not in READ_ROLES
            or type(staff.company_wide_scope) is not bool
            or any(not branch.int for branch in staff.branch_ids)
            or (branch_id is not None and
                (not isinstance(branch_id, UUID) or not branch_id.int))):
        raise StaffAccessDenied("Verified lending read scope required")
    if staff.company_wide_scope:
        if staff.role not in READ_MANAGERS:
            raise StaffAccessDenied("Company-wide read scope not permitted")
    elif (len(staff.branch_ids) != 1
          or (branch_id is not None and branch_id not in staff.branch_ids)):
        raise StaffAccessDenied("One matching verified branch required")
