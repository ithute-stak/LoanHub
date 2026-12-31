"""Advisory read roles must never imply a write grant."""
from dataclasses import replace
from unittest import TestCase
from uuid import UUID, uuid4

from backend.app.staff_authorization import (
    StaffAccessDenied, StaffPermission, VerifiedStaffIdentity, require_staff_permission,
)
from loanhub.staff_read_scope import READ_MANAGERS, READ_ROLES, require_staff_read_scope


class StaffReadScopeTest(TestCase):
    def setUp(self):
        self.company, self.branch, self.other_branch = uuid4(), uuid4(), uuid4()
        self.identity = VerifiedStaffIdentity(uuid4(), self.company, "LOAN_OFFICER",
                                              True, frozenset({self.branch}))

    def scope(self, staff, branch=None, company=None):
        require_staff_read_scope(staff, expected_company_id=company or self.company, branch_id=branch)

    def test_management_and_lending_role_matrix(self):
        for role in READ_ROLES:
            with self.subTest(role=role):
                staff = replace(self.identity, role=role, company_wide_scope=role in READ_MANAGERS,
                                branch_ids=frozenset() if role in READ_MANAGERS else self.identity.branch_ids)
                self.scope(staff)
                self.scope(staff, self.branch)
                if role in READ_MANAGERS:
                    self.scope(staff, self.other_branch)
                else:
                    with self.assertRaises(StaffAccessDenied):
                        self.scope(staff, self.other_branch)

    def test_invalid_identity_role_and_branch_fail_closed(self):
        for staff in (None, replace(self.identity, active=False), replace(self.identity, company_id=uuid4()),
                      replace(self.identity, role="BORROWER"), replace(self.identity, role="FINANCE_OFFICER"),
                      replace(self.identity, company_wide_scope=True),
                      replace(self.identity, branch_ids=frozenset()),
                      replace(self.identity, branch_ids=frozenset({self.branch, self.other_branch})),
                      replace(self.identity, branch_ids=frozenset({UUID(int=0)})),
                      replace(self.identity, company_wide_scope=1)):
            with self.subTest(staff=staff), self.assertRaises(StaffAccessDenied):
                self.scope(staff)
        for branch in (UUID(int=0), str(self.branch), self.other_branch):
            with self.assertRaises(StaffAccessDenied):
                self.scope(self.identity, branch)
        with self.assertRaises(StaffAccessDenied):
            self.scope(self.identity, company=uuid4())

    def test_owner_copy_read_does_not_change_original_command_authorization(self):
        staff = replace(self.identity, role="COMPANY_OWNER_COPY", company_wide_scope=True,
                        branch_ids=frozenset())
        self.scope(staff, self.branch)
        for operation in (StaffPermission.REGISTER_CLIENT, StaffPermission.CREATE_APPLICATION,
                          StaffPermission.PREPARE_OFFER):
            with self.subTest(operation=operation), self.assertRaises(StaffAccessDenied):
                require_staff_permission(staff, expected_company_id=self.company,
                                         branch_id=self.branch, permission=operation)
