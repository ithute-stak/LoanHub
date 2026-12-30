"""Read-only source compatibility review with synthetic in-memory auth grants.

Load the checked-out LoanHub exchange, JWT identity, grant authorization and
context functions themselves, NOT the full application or its database.
The mock database records only the known synthetic authentication SQL.
"""
import ast
import hashlib
import re
import secrets
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, Header, HTTPException, Response
import httpx
import jwt

from backend.app.auth_verification import CentralAccessClaims
from backend.app.identity import CustomerContext
from backend.app.sessions import ActiveSession
from loanhub.borrower_vault import PersistentBorrowerVault
from loanhub.gateway import API
from loanhub.linked_grant import AUDIENCE, ISSUER, ExistingLinkedGrantService

SOURCE = Path(sys.argv.pop(1)).resolve()


def definitions(path, names, env):
    tree = ast.parse(path.read_text())
    selected = [node for node in tree.body if getattr(node, "name", None) in names]
    assert {node.name for node in selected} == set(names)
    for node in selected:
        node.decorator_list = []
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), "exec"), env)
    return env


class Review(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.signing = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.company, self.borrower, self.subject, self.sid, self.user, self.account = (uuid4() for _ in range(6))
        self.key = secrets.token_urlsafe(48)
        self.link = SimpleNamespace(company_id=self.company, borrower_id=self.borrower,
            subject=self.subject, account_id=self.account, user_id=self.user, revoked_at=None)
        self.account_row = SimpleNamespace(id=self.account, company_id=self.company, borrower_id=self.borrower)
        self.user_row = SimpleNamespace(id=self.user, auth_user_id=self.subject, phone="50000000")
        self.grants, self.requests, self.sql = {}, [], []
        self.commits = 0
        self.link_exists = self.eligible = True
        self.override = None
        self.keys = SimpleNamespace(get_signing_key_from_jwt=lambda token: SimpleNamespace(key=self.signing.public_key()))
        env = dict(UUID=UUID, jwt=jwt, secrets=secrets, time=time, re=re, hashlib=hashlib,
                   ISSUER=ISSUER, AUDIENCE=AUDIENCE, HTTPException=HTTPException, Response=Response,
                   Depends=Depends, Header=Header, Session=object, get_db=lambda: None,
                   text=lambda sql: sql, Account=object(), User=SimpleNamespace(auth_user_id=MagicMock(), id=MagicMock()),
                   IntegrityError=type("IntegrityError", (Exception,), {}),
                   os=SimpleNamespace(getenv=lambda key, default=None: {
                       "BORROWER_PORTAL_EXCHANGE_KEY": self.key,
                       "BORROWER_PORTAL_COMPANY_ID": str(self.company),
                       "BORROWER_ACTIVATION_COMPANY_ID": str(self.company)}.get(key, default)),
                   signing_keys=lambda: self.keys)
        def eligible(db, account, company):
            env["require"](db is self and self.eligible and account is self.account_row
                           and account.company_id == company)
            return self.user_row
        env["eligible"] = eligible
        self.exchange = definitions(SOURCE / "routers/borrower_activation.py",
            ("digest", "require", "settings", "phone", "identity", "bound_user", "exchange", "grant_member"), env)
        env["borrower_activation"] = SimpleNamespace(grant_member=env["grant_member"])
        env["oauth2_scheme"] = lambda: None
        self.portal = definitions(SOURCE / "routers/borrower_portal.py", ("member", "account_context"), env)
        self.vault = PersistentBorrowerVault(lambda: self.fail("No database connection"),
            company=self.company, issuer=ISSUER, keys={"fixture": secrets.token_bytes(32)},
            active_key_id="fixture", verify_token_for=lambda *args: None)
        self.service = ExistingLinkedGrantService(company=self.company, vault=self.vault, keys=self.keys,
            exchange_key=self.key, transport_factory=lambda: httpx.MockTransport(self.request))
        self.now = int(time.time())
        self.session = ActiveSession(CustomerContext(str(self.company), str(self.borrower), str(self.subject)),
            self.sid, datetime.now(timezone.utc)+timedelta(minutes=8))
        self.claims = CentralAccessClaims(iss=ISSUER, aud=AUDIENCE, sub=str(self.subject), sid=str(self.sid),
            iat=self.now, exp=self.now+480, token_use="access")

    def execute(self, sql, params):
        self.sql.append(sql)
        if "SELECT * FROM borrower_portal_links WHERE subject" in sql:
            row = self.link if self.link_exists and params == {"sub": self.subject} else None
        elif "UPDATE borrower_portal_grants SET revoked_at" in sql:
            for grant in self.grants.values():
                grant["revoked"] = True
            row = None
        elif "INSERT INTO borrower_portal_grants" in sql:
            assert params["account"] == self.account and params["sid"] == self.sid
            self.grants[params["hash"]] = {"expires": params["expires"], "revoked": False}
            row = None
        elif "JOIN borrower_portal_grants g" in sql:
            grant = self.grants.get(params["hash"])
            row = self.link if (grant and not grant["revoked"] and grant["expires"] > time.time()
                               and self.link_exists) else None
        else:
            self.fail("Unexpected SQL: " + sql)  # no activation/link mutation
        return SimpleNamespace(first=lambda: row)

    def get(self, model, value):
        assert model is self.exchange["Account"] and value == self.account
        return self.account_row

    def query(self, *args):
        result = MagicMock()
        result.filter.return_value.first.return_value = None
        return result

    def commit(self):
        self.commits += 1

    def request(self, request):
        self.requests.append((request.method, request.url.path))
        assert str(request.url).startswith(API + "/")
        try:
            response = Response()
            if request.method == "POST":
                assert request.url.path == "/api/v1/borrower-portal/exchange"
                assert "x-activation" not in request.headers and not request.content
                result = self.exchange["exchange"](response, self,
                    request.headers["x-portal-key"], request.headers["x-identity"], "")
            else:
                assert request.method == "GET" and request.url.path == "/api/v1/borrower-portal/context"
                assert "x-identity" not in request.headers and "x-portal-key" not in request.headers
                identity = self.portal["member"](response, self, request.headers["authorization"].removeprefix("Bearer "))
                result = self.portal["account_context"](identity)
            assert response.headers["cache-control"] == "no-store"
            body = {k: str(v) if isinstance(v, UUID) else v for k, v in result.items()}
            if self.override and request.method == "POST":
                body.update(self.override)
            return httpx.Response(200, json=body)
        except HTTPException as exc:
            return httpx.Response(exc.status_code, json={"error": "synthetic denial"})

    def token(self, **changes):
        claims = dict(iss=ISSUER, aud=AUDIENCE, sub=str(self.subject), sid=str(self.sid), iat=self.now,
            exp=self.now+300, nonce="fixture-nonce", token_use="id", phone_number_verified=True,
            phone_number="50000000")
        claims.update(changes)
        return jwt.encode(claims, self.signing, algorithm="RS256")

    def run_exchange(self, identity):
        # Exercise the real adapter/handler boundary, not a persistent database.
        # The separate PostgreSQL suite exercises the vault transaction itself.
        stored = []
        def persist(session, *, issue, verify):
            assert session == self.session
            candidate = issue()
            if candidate:
                stored.append(candidate)
                return True
            return False
        with patch.object(self.vault, "provision_linked", side_effect=persist):
            self.assertEqual(self.service.provision(self.session, self.claims, identity, "fixture-nonce"), bool(stored))
        return stored

    def test_existing_exchange_and_context(self):
        [grant] = self.run_exchange(self.token())
        self.assertTrue(grant.current())
        self.assertLessEqual(grant.expires_at.timestamp(), self.now+300)
        self.assertEqual(self.requests, [("POST", "/api/v1/borrower-portal/exchange"),
                                         ("GET", "/api/v1/borrower-portal/context")])
        self.assertEqual(self.commits, 1)
        self.assertEqual(self.service.verify(self.session, grant.token), grant.token)
        self.assertIsNone(self.service.verify(ActiveSession(
            CustomerContext(str(self.company), str(uuid4()), str(self.subject)), self.sid, self.session.expires_at), grant.token))
        self.assertIsNone(self.service.verify(ActiveSession(
            CustomerContext(str(uuid4()), str(self.borrower), str(self.subject)), self.sid, self.session.expires_at), grant.token))
        for item in self.grants.values():
            item["revoked"] = True
        self.assertIsNone(self.service.verify(self.session, grant.token))

    def test_reject_bad_signed_claims_before_exchange(self):
        for claims in ({"sid": str(uuid4())}, {"sub": str(uuid4())}, {"nonce":"wrong"},
                       {"phone_number_verified": False}, {"token_use":"access"},
                       {"aud":[AUDIENCE]}, {"exp":self.now-1}, {"iss":"https://not-issuer.invalid"}):
            with self.subTest(claims=claims):
                self.assertEqual(self.run_exchange(self.token(**claims)), [])
        self.assertEqual(self.requests, [])

    def test_wrong_phone_and_inactive_or_missing_link_denied(self):
        self.assertEqual(self.run_exchange(self.token(phone_number="50000001")), [])
        self.eligible = False
        self.assertEqual(self.run_exchange(self.token()), [])
        self.eligible, self.link_exists = True, False
        self.assertEqual(self.run_exchange(self.token()), [])
        self.link_exists = True
        self.link.company_id = uuid4()
        self.assertEqual(self.run_exchange(self.token()), [])
        self.assertEqual(self.commits, 0)
        self.assertFalse(self.grants)

    def test_bad_response_scope_and_expiry_never_stored(self):
        for wrong in ({"company_id":str(uuid4())}, {"borrower_id":str(uuid4())},
                      {"subject":str(uuid4())}, {"sid":str(uuid4())},
                      {"expires_in":True}, {"expires_in":901}, {"token":"unscoped"}):
            self.override = wrong
            self.assertEqual(self.run_exchange(self.token()), [])
        self.assertTrue(all(method == "POST" for method, _ in self.requests))

    def test_second_exchange_revokes_previous_actual_handler_grant(self):
        [first] = self.run_exchange(self.token())
        [next_grant] = self.run_exchange(self.token())
        self.assertNotEqual(first.token, next_grant.token)
        self.assertIsNone(self.service.verify(self.session, first.token))
        self.assertEqual(self.service.verify(self.session, next_grant.token), next_grant.token)
        self.assertEqual(self.commits, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
