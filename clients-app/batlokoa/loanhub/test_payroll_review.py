"""Bounded synthetic multipart and session/tenant checks; no I/O provider."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from uuid import uuid4
import time

import httpx
from fastapi import FastAPI

from backend.app.staff_authorization import VerifiedStaffIdentity
from loanhub.gateway import API, PUBLIC
from loanhub.payroll_review import CAPABILITY, PATH, PayrollReviewService, install, MAX_REQUEST


class ReviewUploadTest(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.company, self.branch = uuid4(), uuid4()
        self.staff = VerifiedStaffIdentity(uuid4(), self.company, "LOAN_OFFICER", True, frozenset({self.branch}))
        self.record = SimpleNamespace(access_token="synthetic", csrf_token="proof", logout_event_id=uuid4())
        self.replies = 0
        self.fields = dict(given_names="Synthetic", surname="Borrower", national_id="111111111111",
                           employee_no="0000007", date_of_birth="1992-02-29", branch_id=str(self.branch))
        self.files = {"identity": ("private-id.pdf", b"%PDF-SYNTHETIC-ID", "application/pdf"),
                      "payslip": ("private-pay.pdf", b"%PDF-SYNTHETIC-PAY", "application/pdf")}
        expiry = int(time.time()) + 600
        self.result = {"ok": True, "proof": f"{expiry}." + "b"*64, "expires_at": expiry,
            "income": {"gross": "3000.01", "net": "2500.00", "deductions": "500.01",
                       "receipt": f"{expiry}." + "b"*64, "signature": "a"*64}}
        self.cfg = SimpleNamespace(store=SimpleNamespace(resolve=lambda cookie: self.record if cookie=="fixture" else None),
                         verifier=SimpleNamespace(verify=lambda token: self.staff, _use_staff_context=False, _allow_unverified_company_owner=False))
        self.service = PayrollReviewService(company=self.company, key=b"r"*32, transport=httpx.MockTransport(self.respond))
        app = FastAPI()
        install(app, self.cfg, self.company, self.service)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=PUBLIC,
            headers={"origin":PUBLIC, "sec-fetch-site":"same-origin", "x-csrf-token":"proof"},
            cookies={"__Host-batlokoa_staff_session":"fixture", "__Host-batlokoa_staff_csrf":"proof"})

    async def asyncTearDown(self):
        await self.client.aclose()

    def respond(self, request):
        self.replies += 1
        self.assertEqual(str(request.url), API + "/api/v1/company-clients/registration-payroll-check")
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.headers["authorization"], "Bearer synthetic")
        self.assertEqual(request.headers["x-company-id"], str(self.company))
        self.assertEqual(request.headers["x-active-role"], self.staff.role.lower())
        self.assertNotIn("cookie", request.headers)
        for value in (b"0000007",b"%PDF-SYNTHETIC-ID",b"%PDF-SYNTHETIC-PAY"):
            self.assertIn(value, request.content)
        self.assertNotIn(b"private-id.pdf", request.content)
        self.assertNotIn(b"private-pay.pdf", request.content)
        if hasattr(self, "replacement"):
            self.record = self.replacement
        return httpx.Response(200, json=self.result)

    async def submit(self, **changes):
        return await self.client.post(PATH, data=changes.pop("data", self.fields),
                                      files=changes.pop("files", self.files), **changes)

    async def test_capability_and_exact_privacy_minimized_match(self):
        response = await self.client.post(CAPABILITY, json={"branch_id":str(self.branch)})
        self.assertEqual(response.json(), {"available": True, "synthetic_only": True, "can_submit":False})
        self.assertEqual(self.replies, 0)
        response = await self.submit()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.replies,1)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(set(response.json()), set(self.result)|{"review_scope"})
        self.assertNotIn("111111111111", response.text)
        self.assertNotIn("Borrower", response.text)

    async def test_owner_copy_advisory_payroll_and_unverified_owner_denial(self):
        self.staff = replace(self.staff, role="COMPANY_OWNER_COPY", branch_ids=frozenset(),
                             company_wide_scope=True)
        response = await self.client.post(CAPABILITY, json={"branch_id":str(self.branch)})
        self.assertEqual(response.json(), {"available":True, "synthetic_only":True, "can_submit":False})
        self.assertEqual((await self.submit()).status_code, 200)
        self.cfg.verifier._allow_unverified_company_owner = True
        self.assertEqual((await self.submit()).status_code, 403)
        self.assertEqual(self.replies, 1)

    async def test_denies_wrong_tenant_branch_csrf_and_injected_scope_before_provider(self):
        for headers in ({"origin":"https://wrong.invalid"}, {"x-company-id":str(self.company)},
                        {"x-csrf-token":"wrong"}, {"authorization":"Bearer bad"},
                        {"sec-fetch-site":"cross-site"}):
            self.assertEqual((await self.submit(headers=headers)).status_code,403)
        fields = {**self.fields, "branch_id":str(uuid4())}
        self.assertEqual((await self.submit(data=fields)).status_code,403)
        self.assertEqual((await self.client.post(CAPABILITY,json={"branch_id":fields["branch_id"]})).status_code,403)
        self.staff = VerifiedStaffIdentity(uuid4(),uuid4(),"COMPANY_OWNER",True,frozenset(),True)
        self.assertEqual((await self.submit()).status_code,403)
        self.assertFalse(self.replies)

    async def test_malformed_duplicate_and_oversize_uploads_never_call_provider(self):
        for data in ({**self.fields, "employee_no":"7A"}, {**self.fields, "given_names":"x"*513},
                     {**self.fields, "date_of_birth":"1992-02-30"}, {**self.fields, "national_id":"0"*12},
                     {**self.fields, "tenant":"untrusted"}):
            self.assertIn((await self.submit(data=data)).status_code,(413,422))
        r = await self.submit(files={**self.files,"identity":("x.png",b"%PDF-invalid","image/png")})
        self.assertEqual(r.status_code,422)
        r = await self.submit(files=[*self.files.items(),("identity",self.files["identity"])])
        self.assertEqual(r.status_code,422)
        self.assertEqual((await self.submit(headers={"content-length":str(MAX_REQUEST+1)})).status_code,413)
        with patch("loanhub.payroll_review.MAX_DOCUMENT", 8):
            self.assertEqual((await self.submit()).status_code,413)
        self.assertEqual((await self.client.post(PATH,content=b"bad",headers={"content-type":"multipart/form-data; boundary=missing"})).status_code,422)
        self.assertFalse(self.replies)

    async def test_utf8_multipart_from_flutter_is_supported(self):
        # package:http adds these two headers for a non-ASCII field.
        fields = dict(self.fields)
        fields["given_names"] = "Sýnthetic"
        req = httpx.Request("POST",PUBLIC+PATH,data=fields,files=self.files)
        payload = req.read().replace(
            b'name="given_names"\r\n\r\n',b'name="given_names"\r\ncontent-type: text/plain; charset=utf-8\r\ncontent-transfer-encoding: binary\r\n\r\n')
        r = await self.client.post(PATH,content=payload,headers={"content-type":req.headers["content-type"]})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(self.replies,1)

    async def test_expiry_extra_fields_unbalanced_and_late_logout_are_not_released(self):
        initial = self.result
        for changed in (
            {**initial, "unexpected":"private"},
            {**initial, "expires_at":int(time.time())-1},
            {**initial, "income":{**initial["income"],"gross":"3000.02"}},
            {**initial, "income":None},
        ):
            self.result=changed
            response=await self.submit()
            self.assertIn(response.status_code,(422,502))
            self.assertNotIn("income",response.json())
            self.assertNotIn("review_scope",response.json())
        self.result=initial
        self.replacement=None
        response=await self.submit()
        self.assertEqual(response.status_code,401)
        self.assertNotIn("review_scope",response.json())

    async def test_review_can_never_construct_a_networked_transport(self):
        with httpx.HTTPTransport() as transport:
            with self.assertRaises(ValueError):
                PayrollReviewService(company=self.company, key=b"x"*32, transport=transport)
