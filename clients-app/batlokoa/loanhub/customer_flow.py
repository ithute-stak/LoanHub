"""Run in a disposable staged gateway. Exercise the actual OIDC and portfolio routes."""
import base64
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from functools import partial
import hashlib
from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
import httpx
import jwt

from backend.app import auth_routes, borrower_portal
from backend.app.borrower_portal import SessionCredential
from backend.app.auth_verification import CentralAuthVerifier
from backend.app.identity import CustomerContext
from backend.app.oidc_id_token import OidcIdTokenVerifier
from backend.app.oidc_login import OidcLoginService
from backend.app.oidc_token_exchange import BackchannelCodeExchanger
from backend.app.sessions import ActiveSession, SessionGrant
from loanhub.gateway import PUBLIC, API, _bind

ISSUER = "https://identity.example.invalid"
CALLBACK = PUBLIC + "/api/v1/auth/callback"
PORTAL = "/api/v1/me/portal"


class MemorySessions:
    """Synthetic single-use login transactions and one revocable test session."""
    transaction = active = None

    async def save(self, transaction, *, expires_seconds):
        self.transaction = transaction

    async def consume(self, *, state):
        if self.transaction and self.transaction.state == state:
            pending, self.transaction = self.transaction, None
            return pending

    async def issue(self, *, claims, tenant_id):
        context = CustomerContext(str(tenant_id), self.borrower, claims.sub)
        expiry = datetime.now(timezone.utc) + timedelta(minutes=5)
        self.active = ActiveSession(context, UUID(claims.sid), expiry)
        return SessionGrant("sample-session", "sample-proof", expiry)

    async def resolve(self, token, *, csrf_token="", require_csrf=False):
        if (token == "sample-session" and self.active and
                self.active.expires_at > datetime.now(timezone.utc) and
                (not require_csrf or csrf_token == "sample-proof")):
            return self.active

    async def revoke(self, token):
        self.active = None


class CustomerFlow(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.oidc = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.hub = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    async def asyncSetUp(self):
        company, borrower, user = uuid4(), str(uuid4()), str(uuid4())
        self.central_sid, self.subject = uuid4(), str(uuid4())
        self.credential_revoked = False
        self.credential_expiry = datetime.now(timezone.utc) + timedelta(seconds=120)
        self.store = MemorySessions()
        self.store.borrower = borrower
        self.proof = dict(company_id=str(company), borrower_id=borrower, user_id=user)
        self.schedule = [dict(number=1, due="2027-01-23", due_minor=10001, paid_minor=0, status="pending")]
        self.portfolio = dict(company_id=str(company), borrower_id=borrower, product=None, applications=[],
            loans=[dict(reference="TEST-1", status="active", balance_minor=10001, schedule=self.schedule)])
        self.token = jwt.encode(dict(user_id=user, exp=int(time.time())+600,
            session_jti="synthetic", token_type="access"), self.hub, algorithm="RS256")
        self.paths = []
        self.wrong_nonce = False
        keys = SimpleNamespace(get_signing_key_from_jwt=lambda _: SimpleNamespace(key=self.oidc.public_key()))
        token_url = ISSUER + "/token"
        login = OidcLoginService(ISSUER, ISSUER + "/authorize", token_url, "test-client", CALLBACK,
            company, CentralAuthVerifier(ISSUER, "test-client", keys), self.store,
            BackchannelCodeExchanger(token_url, "test-client", CALLBACK, httpx.MockTransport(self.exchange)),
            OidcIdTokenVerifier(ISSUER, "test-client", keys), self.store)
        auth = self.auth = auth_routes.AuthRouteConfig(login, self.store, PUBLIC)
        app = FastAPI()
        app.include_router(auth_routes.router)
        app.include_router(borrower_portal.router)
        _bind(app, company, auth=auth,
            public_key=self.hub.public_key(),
            session_token_for=lambda session: SessionCredential(self.token, self.credential_expiry) if (
                not self.credential_revoked and session.central_sid == self.central_sid
                and session.context == CustomerContext(str(company), borrower, self.subject)) else None)
        with self.assertRaises(ValueError):
            _bind(app, uuid4())
        transport = httpx.MockTransport(self.upstream)
        app.state.borrower_portal = replace(app.state.borrower_portal, transport=transport)
        self.app = app
        # Synchronous identity and account-context lookups must also stay in memory.
        self.enterContext(patch("httpx.Client", partial(httpx.Client, transport=transport)))
        self.browser = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
            base_url=PUBLIC, follow_redirects=False, headers={"Sec-Fetch-Site": "same-origin", "Origin": PUBLIC}))

    def exchange(self, request):
        fields = parse_qs(request.content.decode())
        self.assertEqual(str(request.url), ISSUER + "/token")
        self.assertEqual(fields["redirect_uri"], [CALLBACK])
        challenge = hashlib.sha256(fields["code_verifier"][0].encode()).digest()
        self.assertEqual(base64.urlsafe_b64encode(challenge).rstrip(b"=").decode(), self.challenge)
        stamp = int(time.time())
        claims = dict(iss=ISSUER, aud="test-client", sub=self.subject, iat=stamp, nbf=stamp, exp=stamp+600)
        return httpx.Response(200, json=dict(token_type="Bearer",
            access_token=jwt.encode(dict(claims, sid=str(self.central_sid), token_use="access"), self.oidc, algorithm="RS256"),
            id_token=jwt.encode(dict(claims, nonce="wrong" if self.wrong_nonce else self.nonce),
                                self.oidc, algorithm="RS256")))

    def upstream(self, request):
        self.paths.append(request.url.path)
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.headers["authorization"], "Bearer " + self.token)
        self.assertNotIn("cookie", request.headers)
        if str(request.url) == API + "/api/v1/auth/me":
            return httpx.Response(200, json=dict(id=self.proof["user_id"], role="borrower",
                is_verified=True, is_active=True, must_change_password=False))
        if str(request.url) == API + "/api/v1/borrower-portal/context":
            if getattr(self, "revoke_credential_during_grant", False):
                self.credential_revoked = True
            if hasattr(self, "replacement_during_grant"):
                self.store.active = self.replacement_during_grant
            return httpx.Response(200, json=self.proof)
        self.assertEqual(str(request.url), API + "/api/v1/borrower-portal")
        if hasattr(self, "replacement"):
            self.store.active = self.replacement
        if getattr(self, "change_expiry_on_read", False):
            self.credential_expiry -= timedelta(seconds=1)
        if getattr(self, "revoke_credential_on_read", False):
            self.credential_revoked = True
        return httpx.Response(200, json=self.portfolio)

    async def login(self):
        start = await self.browser.get("/api/v1/auth/login")
        self.assertEqual(start.status_code, 303)
        params = httpx.URL(start.headers["location"]).params
        self.assertEqual(params["code_challenge_method"], "S256")
        self.assertEqual(params["redirect_uri"], CALLBACK)
        self.nonce, self.challenge = params["nonce"], params["code_challenge"]
        self.callback = dict(state=params["state"], code="fixture")
        response = await self.browser.get(CALLBACK, params=self.callback, headers={"Accept": "text/html"})
        if not self.wrong_nonce:
            self.assertEqual(response.status_code, 303)
            self.assertEqual(response.headers["location"], PUBLIC + "/borrower/")
            self.assertIn("HttpOnly", response.headers["set-cookie"])
        return response

    async def test_activation_stays_unavailable(self):
        # The reviewed gateway must not accept the upstream account
        # provisioner, which can activate links and bypass its token vault.
        app = FastAPI()
        auth = self.auth
        unsafe = replace(auth, login=replace(auth.login, provisioner=object()))
        with self.assertRaisesRegex(ValueError, "Activation is disabled"):
            _bind(app, auth.login.tenant_id, auth=unsafe,
                  public_key=self.hub.public_key(), session_token_for=lambda *_: SessionCredential(self.token, self.credential_expiry))
        self.assertIsNone(getattr(app.state, "auth_route_config", None))
        self.assertIsNone(getattr(app.state, "borrower_portal", None))
        for signed_in in (False, True):
            if signed_in:
                await self.login()
            response = await self.browser.post("/api/v1/auth/activate",
                json={"code": "a" * 32, "consent": True})
            self.assertEqual(response.status_code, 503)
        self.assertEqual(self.paths, [])

    async def test_loan_schedule_and_logout(self):
        self.assertEqual((await self.browser.get(PORTAL)).status_code, 401)
        await self.login()
        response = await self.browser.get(PORTAL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["loans"][0]["schedule"], self.schedule)
        self.assertEqual(response.json()["loans"][0]["balance_minor"], 10001)
        self.assertTrue(0 < response.json()["expires_in"] <= 120)
        self.assertEqual(response.headers["cache-control"], "no-store")
        for private in ("company_id", "borrower_id", self.token, "sample-session"):
            self.assertNotIn(private, response.text)
        self.assertEqual((await self.browser.post("/api/v1/auth/logout")).status_code, 403)
        logout = await self.browser.post("/api/v1/auth/logout", headers={"X-CSRF-Token": response.json()["csrf"]})
        self.assertEqual(logout.status_code, 200)
        self.assertIsNone(self.store.active)
        self.assertEqual((await self.browser.get(PORTAL)).status_code, 401)
        self.assertEqual(self.paths, ["/api/v1/auth/me", "/api/v1/borrower-portal/context", "/api/v1/borrower-portal"])

    async def test_session_change_or_expiry_discards_the_pending_portfolio(self):
        await self.login()
        session = self.store.active
        for replacement in (
            None,
            replace(session, expires_at=datetime.now(timezone.utc)-timedelta(seconds=1)),
            replace(session, central_sid=uuid4()),
            replace(session, context=replace(session.context, customer_id=str(uuid4()))),
            replace(session, context=replace(session.context, tenant_id=str(uuid4()))),
        ):
            self.store.active = session
            self.replacement = replacement
            response = await self.browser.get(PORTAL)
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.json(), {"code": "SIGN_IN"})
            self.assertNotIn("TEST-1", response.text)
            self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(self.paths.count("/api/v1/borrower-portal"), 5)

    async def test_same_borrower_new_central_sid_cannot_reuse_credential(self):
        await self.login()
        self.store.active = replace(self.store.active, central_sid=uuid4())
        response = await self.browser.get(PORTAL)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.paths, [])
        self.assertNotIn("TEST-1", response.text)

    async def test_revoked_grant_during_verification_stops_before_portfolio(self):
        await self.login()
        self.revoke_credential_during_grant = True
        response = await self.browser.get(PORTAL)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.paths, ["/api/v1/auth/me", "/api/v1/borrower-portal/context"])
        self.assertNotIn("TEST-1", response.text)

    async def test_revoked_grant_during_portfolio_read_is_not_delivered(self):
        await self.login()
        self.revoke_credential_on_read = True
        response = await self.browser.get(PORTAL)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("TEST-1", response.text)
        self.assertIsNotNone(self.store.active)
        self.paths.clear()
        self.assertEqual((await self.browser.get(PORTAL)).status_code, 403)
        self.assertEqual(self.paths, [])

    async def test_grant_deadline_limits_browser_and_expired_proof_never_calls_upstream(self):
        await self.login()
        self.credential_expiry = datetime.now(timezone.utc) + timedelta(seconds=10)
        response = await self.browser.get(PORTAL)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(0 < response.json()["expires_in"] <= 10)
        self.assertGreater(self.store.active.expires_at, self.credential_expiry)
        self.paths.clear()
        self.credential_expiry = datetime.now(timezone.utc) - timedelta(seconds=1)
        response = await self.browser.get(PORTAL)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("TEST-1", response.text)
        self.assertEqual(self.paths, [])

    async def test_longer_grant_still_caps_browser_display_lease(self):
        await self.login()
        self.credential_expiry = datetime.now(timezone.utc) + timedelta(seconds=540)
        self.store.active = replace(self.store.active, expires_at=datetime.now(timezone.utc)+timedelta(seconds=600))
        response = await self.browser.get(PORTAL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["expires_in"], 300)
        self.assertEqual(response.json()["loans"][0]["balance_minor"], 10001)
        self.assertGreater(self.credential_expiry, datetime.now(timezone.utc) + timedelta(seconds=300))

    async def test_credential_without_authenticated_deadline_is_denied(self):
        await self.login()
        for invalid in (self.token, SessionCredential(self.token, datetime.now())):
            self.app.state.borrower_portal = replace(
                self.app.state.borrower_portal, session_credential=lambda _: invalid)
            response = await self.browser.get(PORTAL)
            self.assertEqual(response.status_code, 403)
            self.assertNotIn("TEST-1", response.text)
        self.assertEqual(self.paths, [])

    async def test_changed_grant_expiry_discards_returning_private_data(self):
        await self.login()
        self.change_expiry_on_read = True
        response = await self.browser.get(PORTAL)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("TEST-1", response.text)
        self.assertIn("/api/v1/borrower-portal", self.paths)

    async def test_wrong_nonce_and_replay(self):
        self.wrong_nonce = True
        response = await self.login()
        self.assertEqual(response.status_code, 401)
        self.assertIn('href="/borrower/"', response.text)
        self.wrong_nonce = False
        replay = await self.browser.get(CALLBACK, params=self.callback,
            headers={"cookie": auth_routes.STATE_COOKIE + "=" + self.callback["state"]})
        self.assertEqual(replay.status_code, 401)
        self.assertIsNone(self.store.active)

    async def test_other_tenants_and_accounts(self):
        await self.login()
        for field in ("company_id", "borrower_id"):
            previous, self.proof[field] = self.proof[field], str(uuid4())
            self.assertEqual((await self.browser.get(PORTAL)).status_code, 403)
            self.proof[field] = previous
        self.assertEqual(self.paths, ["/api/v1/auth/me", "/api/v1/borrower-portal/context"] * 2)
        for field in ("company_id", "borrower_id"):
            previous, self.portfolio[field] = self.portfolio[field], str(uuid4())
            response = await self.browser.get(PORTAL)
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("TEST-1", response.text)
            self.assertEqual(self.paths[-1], "/api/v1/borrower-portal")
            self.portfolio[field] = previous

    async def test_upstream_offers_cannot_enable_signing_or_applications(self):
        await self.login()
        self.portfolio["product"] = dict(id=str(uuid4()), name="Synthetic", minimum=10000,
                                          maximum=50000, min_months=1, max_months=6)
        self.portfolio["agreements"] = [dict(id=str(uuid4()), reference="TEST-1", number="DOC-1",
            status="awaiting_signatures", version=1, borrower_signed_at=None, company_signed_at=None, can_sign=True)]
        response = await self.browser.get(PORTAL)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["product"])
        self.assertIs(response.json()["agreements"][0]["can_sign"], False)

    async def test_session_change_during_grant_lookup_stops_before_portfolio(self):
        await self.login()
        session = self.store.active
        for replacement in (
            None,
            replace(session, expires_at=datetime.now(timezone.utc)-timedelta(seconds=1)),
            replace(session, central_sid=uuid4()),
            replace(session, context=replace(session.context, customer_id=str(uuid4()))),
            replace(session, context=replace(session.context, tenant_id=str(uuid4()))),
        ):
            self.store.active = session
            self.replacement_during_grant = replacement
            self.paths.clear()
            response = await self.browser.get(PORTAL)
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.json(), {"code": "SIGN_IN"})
            self.assertEqual(self.paths, ["/api/v1/auth/me", "/api/v1/borrower-portal/context"])
            self.assertIn("no-store", response.headers["cache-control"])

    async def test_agreement_metadata_remains_readable_but_delivery_is_disabled(self):
        # LoanHub's agreement review POST creates an audit row. It is not a
        # read-only operation even for an already-signed agreement.
        agreement_id = str(uuid4())
        self.portfolio["agreements"] = [dict(id=agreement_id, reference="TEST-1", number="DOC-1",
            status="signed", version=1, borrower_signed_at=None, company_signed_at=None, can_sign=False)]
        # An upstream offer cannot override this gateway's capability.
        self.portfolio["agreement_documents_available"] = True
        await self.login()
        response = await self.browser.get(PORTAL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["agreements"][0]["number"], "DOC-1")
        self.assertIs(response.json()["agreement_documents_available"], False)
        self.paths.clear()
        response = await self.browser.post(PORTAL + "/agreements/review",
            json={"id": agreement_id}, headers={"X-CSRF-Token": "sample-proof"})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"code": "DISABLED"})
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(self.paths, [])
        response = await self.browser.get(PORTAL)
        self.assertIs(response.json()["agreement_documents_available"], False)

    async def test_wrong_session_tenant_stops_before_lookup(self):
        await self.login()
        active = self.store.active
        self.store.active = replace(active, context=replace(active.context, tenant_id=str(uuid4())))
        self.assertEqual((await self.browser.get(PORTAL)).status_code, 403)
        self.assertEqual(self.paths, [])

    async def test_session_status_and_logout_respect_tenant(self):
        await self.login()
        active = self.store.active
        self.store.active = replace(active, context=replace(active.context, tenant_id=str(uuid4())))
        self.assertEqual((await self.browser.get("/api/v1/auth/session")).json(),
                         {"authenticated": False})
        response = await self.browser.post("/api/v1/auth/logout",
            headers={"X-CSRF-Token": "sample-proof"})
        self.assertEqual(response.status_code, 401)
        self.assertIsNotNone(self.store.active)
        self.store.active = active
        self.assertEqual((await self.browser.get("/api/v1/auth/session")).json(),
                         {"authenticated": True})
        self.assertEqual(self.paths, [])

    async def test_storage_failure_does_not_fake_logout_or_credential_denial(self):
        await self.login()
        async def unavailable(*args, **kwargs):
            raise RuntimeError("synthetic private DB failure")
        with patch.object(self.store, "resolve", unavailable):
            for response in (await self.browser.get("/api/v1/auth/session"),
                await self.browser.post("/api/v1/auth/logout",
                    headers={"X-CSRF-Token": "sample-proof"})):
                self.assertEqual(response.status_code, 503)
                self.assertIn("no-store", response.headers["cache-control"])
                self.assertNotIn("synthetic private", response.text)
                self.assertNotIn("set-cookie", response.headers)
        with patch.object(self.store, "revoke", unavailable):
            response = await self.browser.post("/api/v1/auth/logout",
                headers={"X-CSRF-Token": "sample-proof"})
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("set-cookie", response.headers)
        self.assertEqual((await self.browser.get("/api/v1/auth/session")).json(),
                         {"authenticated": True})
        self.assertEqual(self.paths, [])

    async def test_injected_scope_and_writes_never_reach_loanhub(self):
        await self.login()
        for headers in ({"X-Company-ID": str(uuid4())}, {"X-Borrower-ID": str(uuid4())},
                        {"Sec-Fetch-Site": "cross-site"}, {"Authorization": "Bearer fixture"}):
            self.assertEqual((await self.browser.get(PORTAL, headers=headers)).status_code, 403)
        for path in ("/applications", "/agreements/sign"):
            response = await self.browser.post(PORTAL + path, json={}, headers={"X-CSRF-Token": "sample-proof"})
            self.assertEqual(response.status_code, 503)
        self.assertEqual(self.paths, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
