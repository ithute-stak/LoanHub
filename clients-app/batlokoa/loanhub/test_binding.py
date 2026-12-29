"""Offline only. Verify actual upstream identity adapters against synthetic signed fixtures."""
import time
import unittest
from types import SimpleNamespace
from uuid import uuid4

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from backend.app.loanhub_identity_verifier import LoanHubIdentityVerifier
from backend.app.loanhub_staff_verifier import LoanHubStaffVerifier, StaffVerificationUnavailable
from loanhub.gateway import API, PUBLIC, tenant, check_binding


class BindingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.company, self.other, self.user, self.borrower = (uuid4() for _ in range(4))
        self.env = {"LOANHUB_BATLOKOA_COMPANY_ID": str(self.company)}
        self.token = jwt.encode(dict(user_id=str(self.user), exp=int(time.time())+120,
                                     session_jti="fixture", token_type="access"), self.key, algorithm="RS256")

    def test_single_tenant(self):
        self.assertEqual(tenant(self.env), self.company)
        for env in ({}, {"LOANHUB_BATLOKOA_COMPANY_ID": "0"*32},
                    {**self.env, "BATLOKOA_EMPLOYEE_COMPANY_ID": str(self.other)},
                    {**self.env, "BATLOKOA_ATTENDANCE_COMPANY_ID": str(self.other)}):
            with self.assertRaises(ValueError):
                tenant(env)

    def test_read_only(self):
        for mode in ("full", "cash", "origination", "unknown"):
            with self.assertRaises(ValueError):
                tenant({**self.env, "BATLOKOA_LENDING_MODE": mode})
        self.assertEqual(tenant({**self.env, "BATLOKOA_LENDING_MODE": "read"}), self.company)

    def test_server_configuration(self):
        auth = SimpleNamespace(login=SimpleNamespace(tenant_id=self.company), public_origin=PUBLIC)
        staff = SimpleNamespace(verifier=SimpleNamespace(_company_id=self.company),
                                public_origin=PUBLIC, loanhub_origin=API)
        check_binding(self.company, staff, auth)
        for obj, field, value in ((auth.login, "tenant_id", self.other),
                                  (staff.verifier, "_company_id", self.other),
                                  (staff, "loanhub_origin", "https://invalid.example")):
            previous = getattr(obj, field)
            setattr(obj, field, value)
            with self.assertRaises(ValueError):
                check_binding(self.company, staff, auth)
            setattr(obj, field, previous)

    def test_authenticated_staff_context(self):
        def respond(request):
            self.assertEqual(request.url.path, "/api/v1/auth/staff-context")
            self.assertEqual(request.url.params["company_id"], str(self.company))
            return httpx.Response(200, json=proof)
        proof = dict(user_id=str(self.user), staff_authorized=True, company_id=str(self.company),
                     role="COMPANY_OWNER", branch_id=None)
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            verify = LoanHubStaffVerifier(origin=API, public_key=self.key.public_key(),
                batlokoa_company_id=self.company, use_staff_context=True, client=client).verify
            self.assertEqual(verify(self.token).company_id, self.company)
            proof["company_id"] = str(self.other)
            with self.assertRaises(StaffVerificationUnavailable):
                verify(self.token)

    def test_authenticated_borrower_context(self):
        def respond(request):
            self.assertEqual(request.url.path, "/api/v1/auth/me")
            return httpx.Response(200, json=dict(id=str(self.user), role="borrower", is_active=True,
                                                   is_verified=True, must_change_password=False))
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            verify = LoanHubIdentityVerifier(base_url=API, public_key=self.key.public_key(), client=client,
                resolve_borrower_mapping=lambda user: (str(self.company), str(self.borrower)))
            self.assertIsNotNone(verify(self.token, str(self.company), str(self.borrower)))
            self.assertIsNone(verify(self.token, str(self.other), str(self.borrower)))
            self.assertIsNone(verify(self.token, str(self.company), str(uuid4())))
