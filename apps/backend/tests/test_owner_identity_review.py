from inspect import signature
from types import SimpleNamespace as Row
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

from routers import auth, company as api


class OwnerReviewTests(TestCase):
    def setUp(self):
        self.company = Row(id=uuid4(), is_active=True, status=api.CompanyStatus.APPROVED)
        self.admin = Row(id=uuid4(), role=api.UserRole.SUPERADMIN)
        self.owner = Row(id=uuid4(), person=None, email=None, phone="50000000",
                         is_active=True, is_verified=False, must_change_password=False,
                         role=api.UserRole.COMPANY_OWNER)
        self.staff = Row(id=uuid4(), user_id=self.owner.id, user=self.owner)
        self.db = MagicMock()
        query = self.db.query.return_value.filter.return_value
        query.with_for_update.return_value.first.return_value = self.company
        query.with_for_update.return_value.populate_existing.return_value.one.return_value = self.owner
        query.first.return_value = self.owner
        self.review = api.OwnerIdentityReview(
            revision=api.company_owner_account_response(self.staff).revision,
            case_reference="CASE-123", identity_checked=True, authority_checked=True,
        )

    def verify(self):
        with patch.object(api, "company_owner_membership_or_404", return_value=self.staff):
            return api.verify_owner_identity(self.company.id, self.review, self.db, self.admin)

    def test_review_and_audit(self):
        dependency = signature(api.verify_owner_identity).parameters["admin"].default
        self.assertIs(dependency.dependency, api.require_platform_owner)
        self.assertTrue(self.verify().is_verified)
        self.db.add.assert_called_once()
        audit = self.db.add.call_args.args[0]
        self.assertEqual((audit.company_id, audit.record_id, audit.user_id),
                         (self.company.id, self.owner.id, self.admin.id))
        self.assertEqual(audit.event_data["case_reference"], "CASE-123")
        self.assertEqual(audit.before_data, {"is_verified": False})
        self.assertEqual(audit.after_data, {"is_verified": True})
        with self.assertRaises(HTTPException):
            self.verify()
        self.db.commit.assert_called_once()

    def test_reject_stale_inactive_self_and_incomplete(self):
        for obj, key, value in [
            (self.owner, "phone", "50000001"), (self.owner, "is_active", False),
            (self.owner, "must_change_password", True), (self.company, "is_active", False),
            (self.admin, "id", self.owner.id), (self.review, "identity_checked", False),
            (self.review, "authority_checked", False), (self.staff, "id", uuid4()),
        ]:
            with self.subTest(key=key), patch.object(obj, key, value), self.assertRaises(HTTPException):
                self.verify()
        self.db.commit.assert_not_called()
        self.assertFalse(self.owner.is_verified)

    def test_invalid_evidence(self):
        for fields in [{"case_reference": "123456789012"}, {"identity_checked": "true"},
                       {"case_reference": ""}, {"is_verified": True}]:
            with self.assertRaises(ValidationError):
                api.OwnerIdentityReview.model_validate({**self.review.model_dump(), **fields})

    def test_audit_failure_rolls_back(self):
        self.db.add.side_effect = RuntimeError("audit unavailable")
        with self.assertRaises(RuntimeError):
            self.verify()
        self.db.rollback.assert_called_once()
        self.db.commit.assert_not_called()

    def test_generic_update_rejected(self):
        with self.assertRaises(HTTPException) as error:
            auth.update_user(self.owner.id, auth.UserUpdate(is_verified=True), self.db, self.admin)
        self.assertEqual(error.exception.status_code, 403)
        self.db.commit.assert_not_called()
