"""Staged staff read HTTP handlers with synthetic sessions and mock LoanHub.

The session configuration is the injected test boundary, not the persistent
store or a real staff login. No database driver or service is used.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import time
import json
from types import ModuleType, SimpleNamespace
import sys
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
import httpx
import jwt

from backend.app.loanhub_staff_clients import LoanHubStaffClientDirectory
from backend.app.loanhub_registration_review import LoanHubRegistrationReview
from backend.app.loanhub_staff_verifier import LoanHubStaffVerifier, StaffVerificationTemporary
from loanhub.gateway import API, PUBLIC

# Inject only the session/configuration boundary: import the actual staged
# directory and lending router code, not a replacement for those handlers.
login = ModuleType("backend.app.staff_login_routes")
login.COOKIE = "__Host-batlokoa_staff_session"
login.CSRF_COOKIE = "__Host-batlokoa_staff_csrf"
login.NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
login._config = lambda request: request.app.state.staff_login_config
login._same_origin = lambda request, origin: request.headers.get("origin") == origin
with patch.dict(sys.modules, {login.__name__: login}):
    from backend.app import (company_lending, staff_clients_routes,
                             staff_national_id_check_routes, staff_registration_preflight_routes)

DIRECTORY = "/api/v1/staff/clients"
DESK = "/api/v1/staff/lending/"


@dataclass(frozen=True)
class Session:
    access_token: str
    csrf_token: str
    expires_at: datetime
    logout_event_id: UUID


class StaffFlow(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    async def asyncSetUp(self):
        self.company, self.branch, self.user, self.account, self.document = (uuid4() for _ in range(5))
        self.token = jwt.encode(dict(user_id=str(self.user), exp=int(time.time()) + 120,
                                     token_type="access", session_jti="synthetic"), self.key, algorithm="RS256")
        self.original = Session(self.token, "fixture-csrf", datetime.now(timezone.utc) + timedelta(minutes=2), uuid4())
        self.session = self.original
        self.reads = []
        self.revocations = 0
        self.upstream = httpx.Client(transport=httpx.MockTransport(self.respond), trust_env=False)
        verifier = LoanHubStaffVerifier(origin=API, public_key=self.key.public_key(),
                batlokoa_company_id=self.company, client=self.upstream, company_lending=True)
        self.cfg = SimpleNamespace(public_origin=PUBLIC, loanhub_origin=API,
                verifier=verifier, client=self.upstream,
                store=SimpleNamespace(resolve=self.resolve, revoke=self.revoke))
        app = FastAPI()
        app.state.lending_mode = "read"
        app.state.staff_login_config = self.cfg
        app.state.staff_client_directory_enabled = True
        app.state.staff_client_directory = LoanHubStaffClientDirectory(origin=API, client=self.upstream)
        app.include_router(staff_clients_routes.router)
        app.include_router(company_lending.router)
        app.state.staff_registration_identity_review_enabled = True
        app.state.staff_registration_preflight_enabled = True
        app.state.staff_registration_identity_review = LoanHubRegistrationReview(origin=API, client=self.upstream)
        app.include_router(staff_national_id_check_routes.router)
        app.include_router(staff_registration_preflight_routes.router)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=PUBLIC,
            headers={"origin": PUBLIC, "sec-fetch-site": "same-origin", "x-csrf-token": self.original.csrf_token},
            cookies={login.COOKIE: "fixture", login.CSRF_COOKIE: self.original.csrf_token})

    async def asyncTearDown(self):
        await self.client.aclose()
        self.upstream.close()

    def resolve(self, cookie):
        if self.session == "unavailable":
            raise StaffVerificationTemporary("Synthetic store outage")
        if cookie == "fixture" and self.session and self.session.expires_at > datetime.now(timezone.utc):
            return self.session

    def revoke(self, cookie):
        self.revocations += 1
        self.session = None

    def respond(self, request):
        self.assertEqual(request.headers["authorization"], "Bearer " + self.token)
        self.assertNotIn("cookie", request.headers)
        path = request.url.path
        self.reads.append(path)
        if path == "/api/v1/auth/me":
            self.assertEqual(request.method, "GET")
            return httpx.Response(200, json=dict(id=str(self.user), role="loan_officer",
                is_active=True, is_verified=True, must_change_password=False, memberships=[
                    dict(company_id=str(self.company), branch_id=str(self.branch), role="loan_officer", is_active=True)]))
        self.assertEqual(request.headers["x-company-id"], str(self.company))
        self.assertEqual(request.headers["x-active-role"], "loan_officer")
        if path == "/api/v1/company-clients/registration-review":
            self.assertEqual(request.method, "POST")
            self.assertEqual(dict(request.url.params), {})
            self.assertEqual(json.loads(request.content), {"national_id": "TEST-NID", "branch_id": str(self.branch)})
            self.finish()
            return httpx.Response(200, json=dict(decision="manual_review_required", identity_match_found=True,
                legacy_capture_found=False, requires_human_review=True, can_commit=False))
        self.assertEqual(request.method, "GET")
        row = dict(id=str(self.account), account_reference="TEST-CLIENT", full_name="Synthetic Client",
                   company_id=str(self.company), branch_id=str(self.branch), status="active")
        base = "/api/v1/company-clients"
        if path == base:
            self.assertEqual(request.url.params["branch_id"], str(self.branch))
            self.finish()
            return httpx.Response(200, json=[row])
        self.assertTrue(path.startswith(base + "/" + str(self.account)))
        suffix = path.removeprefix(base + "/" + str(self.account))
        if not suffix:
            return httpx.Response(200, json=row)
        if suffix == "/kyc-review":
            self.finish()
            return httpx.Response(200, json={**row, "status": "verified", "eligible": True,
                "identity_verified": True, "address_verified": True, "phone_verified": True,
                "revision": "synthetic-kyc"})
        if suffix == "/profile":
            return httpx.Response(200, json={"client": row, "documents": [
                dict(id=str(self.document), mime_type="application/pdf", document_type="national_id")]})
        self.assertEqual(suffix, f"/files/{self.document}/content")
        self.finish()
        return httpx.Response(200, content=b"%PDF-synthetic-only", headers={"content-type": "application/pdf"})

    def finish(self):
        if hasattr(self, "replacement"):
            self.session = self.replacement

    async def request(self, name):
        if name == "directory":
            return await self.client.get(DIRECTORY)
        if name == "kyc":
            return await self.client.post(DESK + "kyc", json={"target": str(self.account)})
        if name in ("identity", "preflight"):
            payload = {"national_id": "TEST-NID", "branch_id": str(self.branch)}
            if name == "preflight":
                payload.update(first_name="Fixture", last_name="Person", phone="0000000000",
                    date_of_birth="1990-01-01", gender="unspecified", district="Fixture",
                    employment_status="employed", monthly_income="1000.00")
            endpoint = "national-id-check" if name == "identity" else "registration-preflight"
            return await self.client.post(DIRECTORY + "/" + endpoint, json=payload)
        return await self.client.post(DESK + "document",
            json={"target": str(self.account), "quote": str(self.document)})

    async def test_current_session_can_read(self):
        for name, expected in (("directory", b"TEST-CLIENT"), ("kyc", b"synthetic-kyc"),
                               ("document", b"%PDF-synthetic-only"), ("identity", b"existing_or_review"),
                               ("preflight", b"advisory_review_completed")):
            response = await self.request(name)
            self.assertEqual(response.status_code, 200)
            self.assertIn(expected, response.content)
            self.assertIn("no-store", response.headers["cache-control"])
            self.assertNotIn(b"TEST-NID", response.content)
            if name in ("identity", "preflight"):
                data = response.json()
                self.assertFalse(data["registration_authorized"] if name == "identity" else data["can_submit"])

    async def test_late_staff_reads_are_discarded(self):
        for name in ("directory", "kyc", "document", "identity", "preflight"):
            for replacement in (None, replace(self.original, access_token="other"),
                    replace(self.original, csrf_token="rotated"), replace(self.original, logout_event_id=uuid4()),
                    replace(self.original, expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))):
                with self.subTest(name=name, replacement=replacement is None):
                    self.session = self.original
                    self.replacement = replacement
                    response = await self.request(name)
                    self.assertEqual(response.status_code, 401)
                    self.assertNotIn(b"TEST-CLIENT", response.content)
                    self.assertNotIn(b"synthetic-kyc", response.content)
                    self.assertNotIn(b"%PDF", response.content)
                    self.assertNotIn(b"existing_or_review", response.content)
                    self.assertNotIn(b"advisory_review_completed", response.content)
                    self.assertIn("no-store", response.headers["cache-control"])
            self.assertEqual(self.revocations, 0)

    async def test_store_outage_while_reading_does_not_revoke(self):
        for name in ("directory", "kyc", "document", "identity", "preflight"):
            self.session = self.original
            self.replacement = "unavailable"
            response = await self.request(name)
            self.assertEqual(response.status_code, 503)
            self.assertIn("no-store", response.headers["cache-control"])
            self.assertNotIn(b"TEST-CLIENT", response.content)
            self.assertNotIn(b"synthetic-kyc", response.content)
            self.assertNotIn(b"%PDF", response.content)
            self.assertNotIn(b"existing_or_review", response.content)
            self.assertNotIn(b"advisory_review_completed", response.content)
        self.assertEqual(self.revocations, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
