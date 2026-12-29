"""Synthetic ASGI and HTTP transports only. No database or external service."""
import json
import unittest
from types import SimpleNamespace
from uuid import uuid4

import httpx
from fastapi import FastAPI

from backend.app.staff_authorization import VerifiedStaffIdentity
from loanhub.budget import PATH, install
from loanhub.gateway import PUBLIC, API


class PreviewTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.branch, self.company = uuid4(), uuid4()
        self.staff = VerifiedStaffIdentity(uuid4(), self.company, "LOAN_OFFICER", True,
                                           frozenset({self.branch}))
        record = SimpleNamespace(access_token="synthetic", csrf_token="check")
        cfg = SimpleNamespace(store=SimpleNamespace(resolve=lambda cookie: record if cookie == "fixture" else None),
                              verifier=SimpleNamespace(verify=lambda token: self.staff, _use_staff_context=False))
        self.requests = []
        self.result = dict(disposable="2000.00", estimate="300.00", payroll_debt="0.30",
                           source="manual", monthly_commitments="0.30", outside_payroll="0.00",
                           allowances="0.00", minimum_remaining="0.00", remaining="1700.00",
                           limiting_factors=["debt_ratio"])
        self.body = dict(net="2500.00", living="500.00", loanhub="0.10", tracked="0.20",
                         debt="0", payroll_debt="0.30", dependants=0, branch_id=str(self.branch))
        app = FastAPI()
        install(app, cfg, self.company, transport=httpx.MockTransport(self.respond))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=PUBLIC,
            headers={"origin": PUBLIC, "sec-fetch-site": "same-origin", "x-csrf-token": "check"},
            cookies={"__Host-batlokoa_staff_session": "fixture", "__Host-batlokoa_staff_csrf": "check"})

    async def asyncTearDown(self):
        await self.client.aclose()

    def respond(self, request):
        self.assertEqual(str(request.url), API + "/api/v1/company-clients/registration-budget")
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.headers["x-company-id"], str(self.company))
        self.assertEqual(request.headers["x-active-role"], "loan_officer")
        self.assertNotIn("cookie", request.headers)
        payload = json.loads(request.content)
        self.assertNotIn("branch_id", payload)
        self.requests.append(payload)
        return httpx.Response(200, json=self.result)

    async def test_exact_cents(self):
        response = await self.client.post(PATH, json=self.body)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(response.json(), self.result)
        self.assertEqual(self.requests[0]["tracked"], "0.20")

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

    async def test_synthetic_payroll(self):
        self.body.pop("net")
        self.body["payroll"] = dict(gross="3000", net="2500", deductions="500",
                                    signature="a"*64, receipt="1234567890."+"b"*64)
        self.result["source"] = "matched_payslip"
        response = await self.client.post(PATH, json=self.body)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("receipt", response.text)
        self.assertNotIn("net", self.requests[0])

    async def test_no_unexpected_upstream_fields(self):
        self.result["private"] = "do-not-forward"
        response = await self.client.post(PATH, json=self.body)
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("do-not-forward", response.text)
