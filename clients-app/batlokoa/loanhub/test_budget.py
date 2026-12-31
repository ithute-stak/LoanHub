"""Synthetic ASGI and HTTP transports only. No database or external service."""
import json
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI

from backend.app.staff_authorization import VerifiedStaffIdentity
from backend.app.loanhub_staff_verifier import StaffVerificationTemporary
from loanhub.budget import PATH, Payroll, install
from loanhub.payroll_review import PayrollReviewService
from loanhub.gateway import PUBLIC, API


class PreviewTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.branch, self.company = uuid4(), uuid4()
        self.staff = VerifiedStaffIdentity(uuid4(), self.company, "LOAN_OFFICER", True,
                                           frozenset({self.branch}))
        self.record = SimpleNamespace(access_token="synthetic", csrf_token="check", logout_event_id=uuid4())
        cfg = SimpleNamespace(loanhub_origin=API, store=SimpleNamespace(resolve=self.resolve),
                              verifier=SimpleNamespace(verify=lambda token: self.staff, _use_staff_context=False, _allow_unverified_company_owner=False))
        self.cfg = cfg
        self.requests = []
        self.result = dict(disposable="2000.00", estimate="300.00", payroll_debt="0.30",
                           source="manual", monthly_commitments="0.30", outside_payroll="0.00",
                           allowances="0.00", minimum_remaining="0.00", remaining="1700.00",
                           limiting_factors=["debt_ratio"])
        self.body = dict(net="2500.00", living="500.00", loanhub="0.10", tracked="0.20",
                         debt="0", payroll_debt="0.30", dependants=0, branch_id=str(self.branch))
        app = FastAPI()
        self.review = PayrollReviewService(company=self.company, key=b"r"*32,
            transport=httpx.MockTransport(lambda _: self.fail("No verification call expected")))
        install(app, cfg, self.company, transport=httpx.MockTransport(self.respond), review=self.review)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=PUBLIC,
            headers={"origin": PUBLIC, "sec-fetch-site": "same-origin", "x-csrf-token": "check"},
            cookies={"__Host-batlokoa_staff_session": "fixture", "__Host-batlokoa_staff_csrf": "check"})

    async def asyncTearDown(self):
        await self.client.aclose()

    def resolve(self, cookie):
        if self.record == "unavailable":
            raise StaffVerificationTemporary("Synthetic store outage")
        return self.record if cookie == "fixture" else None

    def respond(self, request):
        self.assertEqual(str(request.url), API + "/api/v1/company-clients/registration-budget")
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.headers["x-company-id"], str(self.company))
        self.assertEqual(request.headers["x-active-role"], self.staff.role.lower())
        self.assertNotIn("cookie", request.headers)
        payload = json.loads(request.content)
        self.assertNotIn("branch_id", payload)
        self.assertNotIn("review_scope", payload)
        self.requests.append(payload)
        if hasattr(self, "replacement"):
            self.record = self.replacement
        return httpx.Response(200, json=self.result)

    async def test_exact_cents(self):
        response = await self.client.post(PATH, json=self.body)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(response.json(), self.result)
        self.assertEqual(self.requests[0]["tracked"], "0.20")

    async def test_owner_copy_advisory_budget_and_unverified_owner_denial(self):
        self.staff = replace(self.staff, role="COMPANY_OWNER_COPY", branch_ids=frozenset(),
                             company_wide_scope=True)
        response = await self.client.post(PATH, json=self.body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), self.result)
        self.cfg.verifier._allow_unverified_company_owner = True
        self.assertEqual((await self.client.post(PATH, json=self.body)).status_code, 403)
        self.assertEqual(len(self.requests), 1)

    async def test_denied_before_loan_api(self):
        for headers in ({"x-company-id": str(self.company)}, {"x-csrf-token": "invalid"},
                        {"origin": "https://invalid.example"}, {"authorization": "Bearer test"}):
            self.assertEqual((await self.client.post(PATH, json=self.body, headers=headers)).status_code, 403)
        for fields, status in (({"branch_id": str(uuid4())}, 403), ({"dependants": 1.5}, 422),
                               ({"payroll_debt": "0.31"}, 422), ({"company_id": str(uuid4())}, 422),
                               ({"living": "0.001"}, 422), ({"net": "0"}, 422)):
            r = await self.client.post(PATH, json={**self.body, **fields})
            self.assertEqual(r.status_code, status)
        self.staff = VerifiedStaffIdentity(uuid4(), uuid4(), "COMPANY_OWNER", True, frozenset(), True)
        self.assertEqual((await self.client.post(PATH, json=self.body)).status_code, 403)
        self.assertFalse(self.requests)

    def synthetic_payroll(self):
        self.body.pop("net")
        self.body["payroll"] = dict(gross="3000", net="2500", deductions="500",
                                    signature="a"*64, receipt="2000000000."+"b"*64)
        self.result["source"] = "matched_payslip"
        self.seal_payroll()

    def seal_payroll(self):
        self.body["review_scope"] = self.review.scope(self.staff, self.record, self.branch,
            Payroll.model_validate(self.body["payroll"]))

    async def test_synthetic_payroll(self):
        self.synthetic_payroll()
        with patch("loanhub.budget.time", return_value=1999999999):
            response = await self.client.post(PATH, json=self.body)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("receipt", response.text)
        self.assertNotIn("net", self.requests[0])

    async def test_expired_or_unbalanced_payroll_never_reaches_loanhub(self):
        self.synthetic_payroll()
        with patch("loanhub.budget.time", return_value=2000000000):
            response = await self.client.post(PATH, json=self.body)
            self.assertEqual(response.status_code, 422)
        self.body["payroll"]["gross"] = "3000.01"
        self.seal_payroll()
        with patch("loanhub.budget.time", return_value=1999999999):
            response = await self.client.post(PATH, json=self.body)
            self.assertEqual(response.status_code, 422)
        self.assertFalse(self.requests)

    async def test_unsealed_or_changed_payroll_is_denied(self):
        self.synthetic_payroll()
        original = self.body["review_scope"]
        for body in ({**self.body, "review_scope": None},
                     {**self.body, "review_scope": "a"*64},
                     {**self.body, "payroll": {**self.body["payroll"], "net": "2499.99"}}):
            response = await self.client.post(PATH, json=body)
            self.assertEqual(response.status_code, 403)
        self.record = SimpleNamespace(**{**vars(self.record), "logout_event_id": uuid4()})
        response = await self.client.post(PATH, json=self.body)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.body["review_scope"], original)
        self.assertFalse(self.requests)
        self.seal_payroll()
        app = FastAPI()
        install(app, self.cfg, self.company, transport=httpx.MockTransport(self.respond))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=PUBLIC,
                headers=self.client.headers, cookies=self.client.cookies) as client:
            self.assertEqual((await client.post(PATH, json=self.body)).status_code, 403)
        self.assertFalse(self.requests)

    async def test_payroll_expiring_during_estimate_is_not_forwarded(self):
        self.synthetic_payroll()
        with patch("loanhub.budget.time", side_effect=[1999999999, 1999999999, 2000000000]):
            response = await self.client.post(PATH, json=self.body)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("estimate", response.json())

    async def test_payroll_expiring_during_session_recheck_never_reaches_loanhub(self):
        self.synthetic_payroll()
        now = 1999999999
        resolutions = 0

        def resolve(cookie):
            nonlocal now, resolutions
            resolutions += 1
            if resolutions == 2:
                now = 2000000000
            return self.resolve(cookie)

        self.cfg.store.resolve = resolve
        with patch("loanhub.budget.time", side_effect=lambda: now):
            response = await self.client.post(PATH, json=self.body)
        self.assertEqual(response.status_code, 422)
        self.assertFalse(self.requests)
        self.assertEqual(resolutions, 2)
        self.assertNotIn("estimate", response.json())

    async def test_no_unexpected_upstream_fields(self):
        self.result["private"] = "do-not-forward"
        response = await self.client.post(PATH, json=self.body)
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("do-not-forward", response.text)

    async def test_closed_staff_session_discards_pending_result(self):
        original = self.record
        for replacement in (None, SimpleNamespace(**{**vars(original), "access_token": "other"}),
                            SimpleNamespace(**{**vars(original), "csrf_token": "rotated"}),
                            SimpleNamespace(**{**vars(original), "logout_event_id": uuid4()})):
            self.record = original
            self.replacement = replacement
            response = await self.client.post(PATH, json=self.body)
            self.assertEqual(response.status_code, 401)
            self.assertNotIn("estimate", response.json())
        self.assertEqual(len(self.requests), 4)

    async def test_session_change_during_staff_verification_stops_the_estimate(self):
        original = self.record
        def verify(token):
            self.assertEqual(token, original.access_token)
            self.record = SimpleNamespace(**{**vars(original), "logout_event_id": uuid4()})
            return self.staff
        self.cfg.verifier.verify = verify
        response = await self.client.post(PATH, json=self.body)
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("estimate", response.json())
        self.assertFalse(self.requests)

    async def test_temporary_verification_failure_is_unavailable(self):
        def unavailable(token):
            raise StaffVerificationTemporary("Synthetic verifier outage")
        self.cfg.verifier.verify = unavailable
        response = await self.client.post(PATH, json=self.body)
        self.assertEqual(response.status_code, 503)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertNotIn("estimate", response.json())
        self.assertFalse(self.requests)

    async def test_session_store_outage_before_and_after_estimate(self):
        original = self.record
        self.record = "unavailable"
        response = await self.client.post(PATH, json=self.body)
        self.assertEqual(response.status_code, 503)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertFalse(self.requests)
        self.record = original
        self.replacement = "unavailable"
        response = await self.client.post(PATH, json=self.body)
        self.assertEqual(response.status_code, 503)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertNotIn("estimate", response.json())
        self.assertEqual(len(self.requests), 1)

    async def test_inconsistent_cash_flow_is_not_forwarded(self):
        for key, amount in (("estimate", "300.01"), ("remaining", "1699.99"),
                            ("allowances", "0.01"), ("disposable", "2000.01")):
            with self.subTest(key=key):
                previous, self.result[key] = self.result[key], amount
                response = await self.client.post(PATH, json=self.body)
                self.result[key] = previous
                self.assertEqual(response.status_code, 502)
                self.assertNotIn("estimate", response.json())

    async def test_invalid_policy_amounts_are_not_forwarded(self):
        original = self.result.copy()
        for fields in (
            {"allowances": "-0.01", "disposable": "2000.01", "remaining": "1700.01"},
            {"minimum_remaining": "-0.01"},
            {"minimum_remaining": "1700.01"},
        ):
            with self.subTest(fields=fields):
                self.result = {**original, **fields}
                response = await self.client.post(PATH, json=self.body)
                self.assertEqual(response.status_code, 502)
                self.assertNotIn("estimate", response.json())

    async def test_positive_estimate_at_reported_minimum_is_valid(self):
        self.result["minimum_remaining"] = "1700.00"
        response = await self.client.post(PATH, json=self.body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), self.result)

    async def test_zero_limit_and_negative_remaining_are_valid(self):
        self.body.update(living="2500.01", payroll_debt="0.10")
        self.result.update(disposable="-0.31", allowances="0.10", estimate="0.00",
                           payroll_debt="0.10", outside_payroll="0.20", remaining="-0.31",
                           minimum_remaining="100.00")
        response = await self.client.post(PATH, json=self.body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), self.result)

    async def test_staff_context_and_lending_membership_must_agree(self):
        import time
        import jwt
        from cryptography.hazmat.primitives.asymmetric import rsa
        from backend.app.loanhub_staff_verifier import LoanHubStaffVerifier

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        user = str(self.staff.user_id)
        self.record.access_token = jwt.encode(dict(user_id=user, exp=int(time.time()) + 180,
            session_jti="fixture", token_type="access"), key, algorithm="RS256")
        scope = dict(company_id=str(self.company), role="loan_officer", branch_id=str(self.branch))
        membership = dict(scope, is_active=True)
        identity = dict(id=user, role="loan_officer", is_active=True, is_verified=True,
                        must_change_password=False, memberships=[membership])
        reads = []

        def authenticate(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.headers["authorization"], "Bearer " + self.record.access_token)
            self.assertNotIn("cookie", request.headers)
            reads.append(request.url.path)
            if request.url.path == "/api/v1/auth/staff-context":
                self.assertEqual(request.url.params["company_id"], str(self.company))
                return httpx.Response(200, json=dict(scope, user_id=user, staff_authorized=True))
            self.assertEqual(request.url.path, "/api/v1/auth/me")
            return httpx.Response(200, json=identity)

        with httpx.Client(transport=httpx.MockTransport(authenticate)) as client:
            self.cfg.verifier = LoanHubStaffVerifier(origin=API, public_key=key.public_key(),
                batlokoa_company_id=self.company, use_staff_context=True, company_lending=True, client=client)
            self.assertEqual((await self.client.post(PATH, json=self.body)).status_code, 200)
            self.assertEqual(reads, ["/api/v1/auth/staff-context", "/api/v1/auth/me"])
            for record, field, invalid in ((membership, "company_id", str(uuid4())),
                    (membership, "branch_id", str(uuid4())), (membership, "role", "branch_manager"),
                    (identity, "is_verified", False), (identity, "id", str(uuid4()))):
                previous, record[field] = record[field], invalid
                response = await self.client.post(PATH, json=self.body)
                record[field] = previous
                self.assertEqual(response.status_code, 403)
                self.assertNotIn("estimate", response.json())
            self.assertEqual(len(self.requests), 1)
