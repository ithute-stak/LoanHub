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
login.StaffLoginConfig = SimpleNamespace
login.NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
login._config = lambda request: request.app.state.staff_login_config
login._same_origin = lambda request, origin: request.headers.get("origin") == origin
with patch.dict(sys.modules, {login.__name__: login}):
    from backend.app import (company_lending, staff_clients_routes,
                             staff_national_id_check_routes, staff_registration_preflight_routes,
                             staff_registration_branches_routes, staff_registration_employer_routes,
                             staff_registration_readiness_routes)

DIRECTORY = "/api/v1/staff/clients"
DESK = "/api/v1/staff/lending/"
METADATA = {
    "branches": ("registration-branches", b"Fixture Branch"),
    "employers": ("registration-employers", b"Fixture Employer"),
    "readiness": ("registration-readiness", b"NEW_ONLY_REGISTRATION_NOT_RELEASED"),
}
REGISTRATION_READS = ("identity", "preflight", *METADATA)
ALL_READS = ("directory", "kyc", "document", *REGISTRATION_READS)
PRIVATE_MARKERS = (b"TEST-CLIENT", b"synthetic-kyc", b"%PDF", b"existing_or_review",
                   b"advisory_review_completed", *(value[1] for value in METADATA.values()))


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
        self.role = "loan_officer"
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
        app.include_router(staff_registration_branches_routes.router)
        app.include_router(staff_registration_employer_routes.router)
        app.include_router(staff_registration_readiness_routes.router)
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
        if path == "/api/v1/auth/staff-context":
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.params["company_id"], str(self.company))
            return httpx.Response(200, json=dict(user_id=str(self.user), company_id=str(self.company),
                role=self.role, branch_id=None if self.role == "company_owner_copy" else str(self.branch), staff_authorized=True))
        if path == "/api/v1/auth/me":
            self.assertEqual(request.method, "GET")
            if getattr(self, "verification_unavailable", False):
                return httpx.Response(503)
            branch = getattr(self, "identity_branch", None if self.role == "company_owner_copy" else self.branch)
            return httpx.Response(200, json=dict(id=str(self.user), role=self.role,
                is_active=True, is_verified=getattr(self, "identity_verified", True), must_change_password=False, memberships=[
                    dict(company_id=str(getattr(self, "identity_company", self.company)),
                         branch_id=str(branch) if branch is not None else None,
                         role=getattr(self, "identity_role", self.role), is_active=True)]))
        self.assertEqual(request.headers["x-company-id"], str(self.company))
        self.assertEqual(request.headers["x-active-role"], self.role)
        if path == "/api/v1/company-clients/registration-review":
            self.assertEqual(request.method, "POST")
            self.assertEqual(dict(request.url.params), {})
            self.assertEqual(json.loads(request.content), {"national_id": "TEST-NID", "branch_id": str(self.branch)})
            self.finish()
            return httpx.Response(200, json=dict(decision="manual_review_required", identity_match_found=True,
                legacy_capture_found=False, requires_human_review=True, can_commit=False))
        self.assertEqual(request.method, "GET")
        if path == "/api/v1/branches/":
            self.assertEqual(request.url.params["limit"], "100")
            self.finish()
            return httpx.Response(200, json=[
                dict(id=str(self.branch), company_id=str(self.company), name="Fixture Branch", is_active=True),
                dict(id=str(uuid4()), company_id=str(self.company), name="Other Branch", is_active=True),
            ])
        if path == "/api/v1/employer-groups":
            self.assertEqual(request.url.params["limit"], "500")
            self.finish()
            return httpx.Response(200, json=[dict(id=str(uuid4()), code="FIXTURE",
                name="Fixture Employer", is_active=True)])
        if path == "/api/v1/batlokoa/registration/availability":
            self.finish()
            return httpx.Response(200, json=dict(new_only_registration_available=False,
                can_submit_new_only_registration=False, requires_identity_migration_approval=True,
                requires_independent_release_approval=True, reason_code="NEW_ONLY_REGISTRATION_NOT_RELEASED"))
        row = dict(id=str(self.account), account_reference="TEST-CLIENT", full_name="Synthetic Client",
                   company_id=str(self.company), branch_id=str(self.branch), status="active")
        base = "/api/v1/company-clients"
        if path == base:
            if self.role == "company_owner_copy":
                self.assertNotIn("branch_id", request.url.params)
            else:
                self.assertEqual(request.url.params["branch_id"], str(self.branch))
            self.finish()
            return httpx.Response(200, json=[row])
        self.assertTrue(path.startswith(base + "/" + str(self.account)))
        suffix = path.removeprefix(base + "/" + str(self.account))
        if not suffix:
            return httpx.Response(200, json=row)
        if suffix == "/kyc-review":
            self.finish()
            return httpx.Response(200, json={**row, "status": "verified", "eligible": False,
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
        if name in METADATA:
            # These upstream routes construct their own HTTP client. Inject
            # only its transport, not the handler or verification logic.
            real_client = httpx.Client
            with patch.object(httpx, "Client", side_effect=lambda **options: real_client(
                    transport=httpx.MockTransport(self.respond), **options)):
                return await self.client.get(DIRECTORY + "/" + METADATA[name][0])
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
                               ("preflight", b"advisory_review_completed"),
                               *((name, info[1]) for name, info in METADATA.items())):
            response = await self.request(name)
            self.assertEqual(response.status_code, 200)
            self.assertIn(expected, response.content)
            self.assertIn("no-store", response.headers["cache-control"])
            self.assertNotIn(b"TEST-NID", response.content)
            if name in ("identity", "preflight"):
                data = response.json()
                self.assertFalse(data["registration_authorized"] if name == "identity" else data["can_submit"])
            if name == "branches":
                self.assertEqual(response.json()["branches"], [{"id": str(self.branch), "name": "Fixture Branch"}])
            if name == "readiness":
                self.assertFalse(response.json()["can_create_client"])

    async def test_owner_copy_can_read_but_cannot_submit(self):
        self.role = "company_owner_copy"
        for attendance in (False, True):
            self.cfg.verifier = LoanHubStaffVerifier(origin=API, public_key=self.key.public_key(),
                batlokoa_company_id=self.company, client=self.upstream, company_lending=True,
                use_staff_context=attendance)
            for name in ALL_READS:
                with self.subTest(name=name, attendance=attendance):
                    response = await self.request(name)
                    self.assertEqual(response.status_code, 200, name)
                    self.assertIn("no-store", response.headers["cache-control"])
                    if name == "branches":
                        self.assertEqual({row["name"] for row in response.json()["branches"]},
                                         {"Fixture Branch", "Other Branch"})
                    if name == "preflight":
                        self.assertFalse(response.json()["can_submit"])
                    if name == "identity":
                        self.assertFalse(response.json()["registration_authorized"])
                    if name == "readiness":
                        self.assertFalse(response.json()["can_create_client"])
            # A different signed membership cannot be used as the Batlokoa identity.
            self.identity_company = uuid4()
            for name in ALL_READS:
                self.reads.clear()
                response = await self.request(name)
                self.assertIn(response.status_code, (401, 403), name)
                self.assertTrue(set(self.reads) <= {"/api/v1/auth/me", "/api/v1/auth/staff-context"})
                self.session = self.original
            del self.identity_company

    async def test_late_staff_reads_are_discarded(self):
        for name in ALL_READS:
            for replacement in (None, replace(self.original, access_token="other"),
                    replace(self.original, csrf_token="rotated"), replace(self.original, logout_event_id=uuid4()),
                    replace(self.original, expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))):
                with self.subTest(name=name, replacement=replacement is None):
                    self.session = self.original
                    self.replacement = replacement
                    response = await self.request(name)
                    self.assertEqual(response.status_code, 401)
                    for marker in PRIVATE_MARKERS:
                        self.assertNotIn(marker, response.content)
                    self.assertIn("no-store", response.headers["cache-control"])
            self.assertEqual(self.revocations, 0)

    async def test_store_outage_while_reading_does_not_revoke(self):
        for name in ALL_READS:
            self.session = self.original
            self.replacement = "unavailable"
            response = await self.request(name)
            self.assertEqual(response.status_code, 503)
            self.assertIn("no-store", response.headers["cache-control"])
            for marker in PRIVATE_MARKERS:
                self.assertNotIn(marker, response.content)
        self.assertEqual(self.revocations, 0)


    async def test_registration_verification_outage_does_not_revoke(self):
        self.verification_unavailable = True
        for name in ("directory", *REGISTRATION_READS):
            with self.subTest(name=name):
                self.session = self.original
                self.reads.clear()
                response = await self.request(name)
                self.assertEqual(response.status_code, 503)
                self.assertIn("no-store", response.headers["cache-control"])
                self.assertEqual(self.reads, ["/api/v1/auth/me"])
                self.assertEqual(self.session, self.original)
                self.assertEqual(self.revocations, 0)


    async def test_same_origin_browser_gets_need_no_origin_header(self):
        # Same-origin browser GETs normally omit Origin. The directory and
        # readiness GETs must behave like the branch and employer GETs.
        self.client.headers.pop("origin")
        names = ("directory", "branches", "employers", "readiness")
        for name in names:
            self.assertEqual((await self.request(name)).status_code, 200, name)
        self.client.headers["sec-fetch-site"] = "cross-site"
        for name in names:
            self.reads.clear()
            self.assertEqual((await self.request(name)).status_code, 403, name)
            self.assertEqual(self.reads, [])
        self.client.headers["sec-fetch-site"] = "same-origin"
        self.client.headers["origin"] = "https://foreign.example"
        for name in names:
            self.reads.clear()
            self.assertEqual((await self.request(name)).status_code, 403, name)
            self.assertEqual(self.reads, [])


    async def test_store_outage_before_read_does_not_revoke(self):
        self.session = "unavailable"
        for name in ALL_READS:
            self.reads.clear()
            response = await self.request(name)
            self.assertEqual(response.status_code, 503, name)
            self.assertIn("no-store", response.headers["cache-control"])
            self.assertEqual(self.reads, [])
        self.assertEqual(self.revocations, 0)


    async def test_attendance_membership_is_not_private_lending_identity(self):
        self.cfg.verifier = LoanHubStaffVerifier(origin=API, public_key=self.key.public_key(),
            batlokoa_company_id=self.company, client=self.upstream, company_lending=True,
            use_staff_context=True)
        for name in ALL_READS:
            self.reads.clear()
            self.identity_verified = False
            response = await self.request(name)
            self.assertEqual(response.status_code, 403, name)
            self.assertEqual(self.reads, ["/api/v1/auth/staff-context", "/api/v1/auth/me"])
            self.assertIs(self.session, self.original)
            self.identity_verified = True
            self.identity_branch = uuid4()
            self.reads.clear()
            response = await self.request(name)
            self.assertEqual(response.status_code, 403, name)
            self.assertEqual(self.reads, ["/api/v1/auth/staff-context", "/api/v1/auth/me"])
            self.assertIs(self.session, self.original)
            self.identity_branch = self.branch
            self.reads.clear()
            response = await self.request(name)
            self.assertEqual(response.status_code, 200, name)
            self.assertEqual(self.reads[:2], ["/api/v1/auth/staff-context", "/api/v1/auth/me"])
        self.assertEqual(self.revocations, 0)


class StaffLendingWorkflow(unittest.IsolatedAsyncioTestCase):
    """Full read chain with the same strict mock used by persistent browser CI."""

    async def asyncSetUp(self):
        from loanhub.staff_lending_fixture import LendingWorkflowFixture
        self.fixture = f = LendingWorkflowFixture()
        self.record = Session(f.token, "fixture-proof",
            datetime.now(timezone.utc) + timedelta(minutes=5), uuid4())
        self.upstream = httpx.Client(transport=httpx.MockTransport(f.respond), trust_env=False)
        verifier = LoanHubStaffVerifier(origin=API, public_key=f.key.public_key(),
            batlokoa_company_id=f.company, client=self.upstream, company_lending=True)
        self.app = FastAPI()
        self.app.state.lending_mode = "read"
        self.app.state.staff_login_config = SimpleNamespace(public_origin=PUBLIC, loanhub_origin=API,
            verifier=verifier, client=self.upstream, store=SimpleNamespace(
                resolve=lambda cookie: self.record if cookie == "fixture" else None,
                revoke=lambda _: None))
        self.app.include_router(company_lending.router)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=PUBLIC,
            headers={"origin": PUBLIC, "sec-fetch-site": "same-origin", "x-csrf-token": "fixture-proof"},
            cookies={login.COOKIE: "fixture", login.CSRF_COOKIE: "fixture-proof"})

    async def asyncTearDown(self):
        await self.client.aclose()
        self.upstream.close()

    async def read(self, op, payload=None):
        response = await self.client.post(DESK + op, json=payload or {})
        self.assertIn("no-store", response.headers["cache-control"])
        return response

    async def test_complete_client_lending_projection(self):
        from loanhub.staff_lending_fixture import FIRST_REF, SECOND_REF, LOAN_REF, DOCUMENT_REF, PRIVATE_MARKER, FOREIGN_MARKER
        f = self.fixture
        dashboard = await self.read("dashboard-overview")
        self.assertEqual(dashboard.status_code, 200)
        self.assertFalse(dashboard.json()["access"]["write"])
        self.assertFalse(dashboard.json()["access"]["cash"])
        self.assertEqual(dashboard.json()["book"]["items"][0]["balance"], "120.01")
        self.assertNotIn(FOREIGN_MARKER.encode(), dashboard.content)
        clients = await self.read("clients")
        self.assertEqual(clients.status_code, 200)
        self.assertEqual([r["account_reference"] for r in clients.json()["rows"]], [FIRST_REF, SECOND_REF])
        self.assertNotIn(PRIVATE_MARKER.encode(), clients.content)
        target = {"target": str(f.account)}
        view = await self.read("client-loans", target)
        self.assertEqual(view.status_code, 200)
        loan, = view.json()["rows"]
        self.assertEqual((loan["loan_reference"], loan["balance"]), (LOAN_REF, "120.01"))
        self.assertEqual([row["total_due"] for row in loan["schedule"]], ["120.01"])
        self.assertNotIn(PRIVATE_MARKER.encode(), view.content)
        docs = await self.read("documents", target)
        self.assertEqual(docs.status_code, 200)
        self.assertEqual([r["reference"] for r in docs.json()["rows"]], [DOCUMENT_REF])
        self.assertNotIn(PRIVATE_MARKER.encode(), docs.content)
        kyc = await self.read("kyc", target)
        self.assertEqual(kyc.status_code, 200)
        self.assertTrue(kyc.json()["identity_verified"])
        self.assertFalse(kyc.json()["eligible"])
        for op in ("client-loans", "documents"):
            second = await self.read(op, {"target": str(f.second_account)})
            self.assertEqual(second.status_code, 200)
            self.assertEqual(second.json()["rows"], [])

    async def test_inconsistent_provider_data_is_not_released(self):
        from loanhub.staff_lending_fixture import FOREIGN_MARKER, DOCUMENT_REF, PRIVATE_MARKER
        f = self.fixture
        failed = await self.read("clients", {"search": "fixture-failure"})
        self.assertEqual(failed.status_code, 403)
        self.assertNotIn(FOREIGN_MARKER.encode(), failed.content)
        self.assertEqual((await self.read("clients", {"search": "fixture-failure"})).status_code, 200)
        f.wrong_borrower = True
        failed = await self.read("client-loans", {"target": str(f.account)})
        self.assertEqual(failed.status_code, 502)
        self.assertNotIn(FOREIGN_MARKER.encode(), failed.content)
        f.wrong_borrower = False
        f.wrong_profile = True
        failed = await self.read("documents", {"target": str(f.account)})
        self.assertEqual(failed.status_code, 403)
        self.assertNotIn(DOCUMENT_REF.encode(), failed.content)
        self.assertNotIn(PRIVATE_MARKER.encode(), failed.content)

    async def test_read_mode_never_calls_provider_non_read_method(self):
        # A legitimate verified branch-manager role has cashier permission
        # in the original app; the independent read-only release must still
        # prevent cash preview and every financial or registration command.
        f = self.fixture
        f.role = "branch_manager"
        for op, payload in (
                ("preview", {"target": str(f.loan_id), "amount": "10.00"}),
                ("repay", {"target": str(f.loan_id), "amount": "10.00"}),
                ("quote", {"target": str(f.loan_id)}),
                ("disburse", {"target": str(f.loan_id)}),
                ("settle", {"target": str(f.loan_id)}),
                ("register", {}), ("verify-kyc", {"target": str(f.account)}),
                ("issue-access", {"target": str(f.account)})):
            with self.subTest(op=op):
                result = await self.read(op, payload)
                self.assertEqual(result.status_code, 403, op)
        self.assertTrue(all(path.startswith("/api/v1/loans/") for path, _ in f.provider_reads))
        # Independently execute the final outbound guard, without going
        # through an individual command's own release-mode condition.
        cfg = self.app.state.staff_login_config
        desk = company_lending.Desk(self.upstream, cfg, cfg.verifier.verify(f.token),
                                   self.record, "read")
        before = list(f.provider_reads)
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.assertRaises(company_lending.Denied) as denied:
                desk.call("loans/", method)
            self.assertEqual(denied.exception.status, 403)
        self.assertEqual(f.provider_reads, before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
