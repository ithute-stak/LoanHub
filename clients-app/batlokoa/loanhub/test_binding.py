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
from loanhub.gateway import API, PUBLIC, tenant, check_binding, check_startup, check_public_binding, create_app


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
                    {**self.env, "BORROWER_PORTAL_COMPANY_ID": str(self.other)},
                    {**self.env, "BATLOKOA_ATTENDANCE_COMPANY_ID": str(self.other)}):
            with self.assertRaises(ValueError):
                tenant(env)

    def test_read_only(self):
        for mode in ("full", "cash", "origination", "unknown"):
            with self.assertRaises(ValueError):
                tenant({**self.env, "BATLOKOA_LENDING_MODE": mode})
        self.assertEqual(tenant({**self.env, "BATLOKOA_LENDING_MODE": "read"}), self.company)

    def test_server_configuration(self):
        sessions = object()
        login = SimpleNamespace(tenant_id=self.company, sessions=sessions,
                                redirect_uri=PUBLIC + "/api/v1/auth/callback")
        auth = SimpleNamespace(login=login, public_origin=PUBLIC, sessions=sessions)
        staff = SimpleNamespace(verifier=SimpleNamespace(_company_id=self.company),
                                public_origin=PUBLIC, loanhub_origin=API)
        check_binding(self.company, staff, auth)
        for obj, field, value in ((auth.login, "tenant_id", self.other),
                                  (auth.login, "redirect_uri", PUBLIC + "/other/api/v1/auth/callback"),
                                  (auth, "sessions", object()),
                                  (staff.verifier, "_company_id", self.other),
                                  (staff, "loanhub_origin", "https://invalid.example")):
            previous = getattr(obj, field)
            setattr(obj, field, value)
            with self.assertRaises(ValueError):
                check_binding(self.company, staff, auth)
            setattr(obj, field, previous)

    def test_startup_rejects_partial_or_reused_bindings(self):
        self.assertIsNone(check_startup(SimpleNamespace(), self.company, None))
        for fields in (dict(batlokoa_binding=self.company), dict(batlokoa_binding=self.other),
                       dict(auth_route_config=object()), dict(borrower_portal=object()),
                       dict(lending_mode="read"), dict(lending_mode="cash"),
                       dict(staff_account_creation_enabled=True)):
            with self.assertRaises(ValueError):
                check_startup(SimpleNamespace(**fields), self.company, None)

    def test_public_factory_rejects_review_only_and_partial_inputs(self):
        import os
        from unittest.mock import patch
        self.assertIsNone(check_public_binding(self.company, None, None, None, None))
        with patch.dict(os.environ, self.env, clear=True):
            for options in ({"payroll_review": object()}, {"public_key": self.key.public_key()},
                            {"session_token_for": lambda *_: None}, {"registration": object()},
                            {"issuer_metadata": object()}, {"signing_keys": object()},
                            {"staff_registration": object()}, {"staff_sessions": object()},
                            {"staff_public_key": self.key.public_key()}):
                # Reject before the cached upstream application is imported or
                # a synthetic review adapter is ever attached.
                with self.assertRaises(ValueError):
                    create_app(**options)

    def test_independent_staff_registration_denies_legacy_and_partial_approvals(self):
        from dataclasses import replace
        from loanhub.staff_runtime import ApprovedStaffRegistration, validate_independent_registration
        approved = ApprovedStaffRegistration(self.company, PUBLIC, API, "a"*64,
            "fixture_schema", "fixture_role", True, True)
        validate_independent_registration(self.company, approved, self.env)
        for drift in (replace(approved, company=self.other),
                      replace(approved, public_origin=PUBLIC+"/"),
                      replace(approved, loanhub_origin="https://other.invalid"),
                      replace(approved, loanhub_key_sha256="arbitrary"),
                      replace(approved, expected_role="role;bad"),
                      replace(approved, expected_schema=""),
                      replace(approved, staff_identity_reviewed=False),
                      replace(approved, persistent_session_policy_reviewed=False),
                      replace(approved, client_directory_reviewed=1),
                      replace(approved, identity_review_reviewed="true")):
            with self.assertRaises(ValueError):
                validate_independent_registration(self.company, drift, self.env)
        for flag in ("BATLOKOA_EMPLOYEE_PILOT_MODE", "BATLOKOA_STAFF_SESSION_MODE",
                     "BATLOKOA_ATTENDANCE_MODE", "BATLOKOA_LENDING_MODE",
                     "BATLOKOA_EMPLOYEE_READONLY_DIRECTORY", "BATLOKOA_STAFF_NATIONAL_ID_CHECK"):
            with self.assertRaises(ValueError):
                validate_independent_registration(self.company, approved, {**self.env, flag: "enabled"})

    def test_reviewed_provider_urls_are_canonical_exact_origin(self):
        from loanhub.gateway import _reviewed_issuer_endpoint
        issuer = "https://auth.ithute.co.ls"
        for suffix in ("/authorize", "/oauth/token", "/.well-known/jwks.json"):
            self.assertTrue(_reviewed_issuer_endpoint(issuer, issuer + suffix))
        for endpoint in (issuer, issuer + "/", issuer + "/token?code=bad",
                         issuer + "/token#fragment", issuer + "/../token", issuer + "//token",
                         issuer + "/%2e%2e/token", issuer + "/token\\x", issuer + "/token\n",
                         issuer + ":443/token", issuer + ".invalid/token",
                         "https://foreign.example.invalid/token", "http://auth.ithute.co.ls/token"):
            self.assertFalse(_reviewed_issuer_endpoint(issuer, endpoint), repr(endpoint))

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

    def test_staff_directory_is_bound_to_verified_membership(self):
        from backend.app.loanhub_staff_clients import LoanHubStaffClientDirectory, StaffDirectoryUnavailable
        from backend.app.staff_authorization import StaffAccessDenied

        branch = uuid4()
        membership = dict(company_id=str(self.company), role="loan_officer",
                          is_active=True, branch_id=str(branch))
        row = dict(id=str(uuid4()), full_name="Synthetic Client", account_reference="TEST-001",
                   company_id=str(self.company), branch_id=str(branch), status="active")
        calls = []

        def respond(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.headers["authorization"], "Bearer " + self.token)
            calls.append(request.url.path)
            if request.url.path == "/api/v1/auth/me":
                return httpx.Response(200, json=dict(id=str(self.user), role="loan_officer",
                    is_active=True, is_verified=True, must_change_password=False, memberships=[membership]))
            self.assertEqual(request.url.path, "/api/v1/company-clients")
            self.assertEqual(request.headers["x-company-id"], str(self.company))
            self.assertEqual(request.headers["x-active-role"], "loan_officer")
            self.assertEqual(request.url.params["branch_id"], str(branch))
            return httpx.Response(200, json=[row])

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            verify = LoanHubStaffVerifier(origin=API, public_key=self.key.public_key(),
                batlokoa_company_id=self.company, client=client, company_lending=True).verify
            staff = verify(self.token)
            directory = LoanHubStaffClientDirectory(origin=API, client=client)
            args = dict(verified_staff=staff, staff_access_token=self.token)
            self.assertEqual(directory.search(**args)[0].branch_id, branch)
            with self.assertRaises(StaffAccessDenied):
                directory.search(**args, branch_id=uuid4())
            self.assertEqual(len(calls), 2)
            for key in ("branch_id", "company_id"):
                previous, row[key] = row[key], str(uuid4())
                with self.assertRaises(StaffDirectoryUnavailable):
                    directory.search(**args)
                row[key] = previous
            membership["company_id"] = str(self.other)
            with self.assertRaises(StaffVerificationUnavailable):
                verify(self.token)

    def test_scoped_loan_read_adapter(self):
        # This is the upstream read adapter, not the separate OIDC portal route.
        import asyncio
        from backend.app.borrower_credential_gate import GuardedBorrowerTokenSource
        from backend.app.loanhub_adapter import LoanHubBorrowerReadAdapter, LoanHubReadError
        from backend.app.loanhub_grant_broker import LoanHubBorrowerGrantBroker
        from backend.app.loanhub_remote_borrower_context import LoanHubRemoteBorrowerContext

        company, borrower = str(self.company), str(self.borrower)
        context = dict(user_id=str(self.user), role="borrower", company_id=company, borrower_id=borrower,
                       account_active=True, session_active=True)
        row = dict(id=str(uuid4()), status="active", balance="234.05", company_id=company, borrower_id=borrower)
        paths = []

        def respond(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.headers["authorization"], "Bearer " + self.token)
            paths.append(request.url.path)
            if request.url.path == "/api/v1/auth/me":
                return httpx.Response(200, json=dict(id=str(self.user), role="borrower",
                    is_active=True, is_verified=True, must_change_password=False))
            if request.url.path == "/api/v1/auth/borrower-context":
                self.assertEqual(request.url.params["company_id"], company)
                return httpx.Response(200, json=context)
            self.assertEqual(request.url.path, "/api/v1/loans/")
            self.assertNotIn("x-active-role", request.headers)
            return httpx.Response(200, json=[row])

        async def exercise():
            transport = httpx.MockTransport(respond)
            with httpx.Client(transport=transport) as client:
                verify = LoanHubIdentityVerifier(base_url=API, public_key=self.key.public_key(), client=client,
                    resolve_remote_borrower_context=LoanHubRemoteBorrowerContext(base_url=API, client=client))
                broker = LoanHubBorrowerGrantBroker(token_for=lambda *_: self.token, verify_token_for=verify)
                async with httpx.AsyncClient(transport=transport) as http:
                    read = LoanHubBorrowerReadAdapter(base_url=API, client=http,
                        borrower_token_for=GuardedBorrowerTokenSource(broker)).list_customer_loans
                    args = dict(tenant_id=company, customer_id=borrower)
                    self.assertEqual((await read(**args))[0].outstanding.minor_units, 23405)
                    self.assertEqual(paths, ["/api/v1/auth/me", "/api/v1/auth/borrower-context", "/api/v1/loans/"])
                    for field in ("company_id", "borrower_id", "user_id", "session_active", "account_active"):
                        previous, context[field] = context[field], False if field.endswith("active") else str(uuid4())
                        with self.assertRaises(LoanHubReadError):
                            await read(**args)
                        context[field] = previous
                    self.assertEqual(paths.count("/api/v1/loans/"), 1)
                    for key, value in (("company_id", str(self.other)), ("borrower_id", str(uuid4())),
                                       ("balance", "234.051")):
                        previous, row[key] = row[key], value
                        with self.assertRaises(LoanHubReadError):
                            await read(**args)
                        row[key] = previous

        asyncio.run(exercise())
