"""Synthetic two-worker HTTP boundary tests against the disposable local database.

Only invoked by the isolated runner. Existing source stores, signed mock tokens,
and staged gateway routes are used, not a fake session resolver.
"""
import base64
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from functools import partial
import hashlib
import os
from pathlib import Path
import secrets
from types import SimpleNamespace
import time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import asyncpg
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
import httpx
import jwt
import psycopg
import pytest
import pytest_asyncio

from backend.app import auth_routes, borrower_portal, staff_login_routes
from backend.app.auth_verification import CentralAccessClaims, CentralAuthVerifier
from backend.app.link_store import PostgresCustomerLinkStore
from backend.app.loanhub_staff_verifier import LoanHubStaffVerifier
from backend.app.oidc_id_token import OidcIdTokenVerifier
from backend.app.oidc_login import OidcLoginService
from backend.app.oidc_token_exchange import BackchannelCodeExchanger
from backend.app.oidc_transaction_store import PostgresOidcTransactionStore
from backend.app.sessions import PostgresSessionStore
from backend.app.staff_session_store import PostgresStaffSessionStore
from loanhub.gateway import API, PUBLIC, _bind

# Refuse execution with a supplied external database (even accidentally).
URL = os.environ.get("BATLOKOA_LINK_TEST_POSTGRES_URL", "")
SOCKET = os.environ.get("PERSISTENCE_REVIEW_SOCKET", "")
assert SOCKET and Path(SOCKET).is_dir() and Path(SOCKET).name == "socket"
url = urlsplit(URL)
assert (url.scheme, url.netloc, url.path, parse_qs(url.query)) == (
    "postgresql", "batlokoa_review@", "/batlokoa_review",
    {"host": [SOCKET], "port": ["55439"]})
ISSUER = "https://synthetic.example.invalid"
CALLBACK = PUBLIC + "/api/v1/auth/callback"
PORTAL = "/api/v1/me/portal"
HEADERS = {"origin": PUBLIC, "sec-fetch-site": "same-origin"}


@pytest_asyncio.fixture
async def local_database():
    schema = "integrated_" + uuid4().hex
    admin = await asyncpg.connect(URL)
    await admin.execute(f'CREATE SCHEMA "{schema}"')
    pools = []
    async def pool():
        result = await asyncpg.create_pool(URL, min_size=1, max_size=3)
        pools.append(result)
        return result
    try:
        for name in ("001_customer_account_links", "002_customer_sessions", "003_oidc_login_transactions"):
            await admin.execute(Path("backend/migrations", name+".sql").read_text()
                                .replace('"public".', f'"{schema}".'))
        yield schema, pool, admin
    finally:
        for item in pools:
            await item.close()
        await admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await admin.close()


def browser(app, *, cookies=None):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=PUBLIC,
                             headers=HEADERS, follow_redirects=False, cookies=cookies)


@pytest.mark.asyncio
async def test_customer_callback_restart_tenant_denial_and_revocation(local_database, monkeypatch):
    schema, make_pool, admin = local_database
    pool_a, pool_b = await make_pool(), await make_pool()
    company, borrower, subject, sid, user = (uuid4() for _ in range(5))
    other_tenant, other_borrower, other_subject = (uuid4() for _ in range(3))
    links = PostgresCustomerLinkStore(pool_a, schema=schema)
    for tenant, client, sub in ((company, borrower, subject),
                                (other_tenant, other_borrower, other_subject)):
        await links.bind_once(issuer=ISSUER, subject=str(sub), tenant_id=tenant,
                              borrower_id=client, proof_id="synthetic-proof-"+str(sub),
                              consent_reference="synthetic-consent-"+str(sub))
    key, hub = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
    keys = SimpleNamespace(get_signing_key_from_jwt=lambda _: SimpleNamespace(key=key.public_key()))
    encryption = Fernet.generate_key()
    hub_token = jwt.encode(dict(user_id=str(user), exp=int(time.time())+600,
                                session_jti="synthetic", token_type="access"), hub, algorithm="RS256")
    exchanged, reads = [], []
    challenge = nonce = ""
    revoke_on_read = ""
    async def exchange(request):
        fields = parse_qs(request.content.decode())
        assert str(request.url) == ISSUER + "/token"
        assert fields["redirect_uri"] == [CALLBACK]
        assert base64.urlsafe_b64encode(hashlib.sha256(fields["code_verifier"][0].encode()).digest()
                                        ).rstrip(b"=").decode() == challenge
        exchanged.append(fields["code"][0])
        now = int(time.time())
        claims = dict(iss=ISSUER, aud="review", sub=str(subject), iat=now, nbf=now, exp=now+600)
        return httpx.Response(200, json=dict(token_type="Bearer",
            access_token=jwt.encode(dict(claims, sid=str(sid), token_use="access"), key, algorithm="RS256"),
            id_token=jwt.encode(dict(claims, nonce=nonce), key, algorithm="RS256")))

    def scope(request):
        assert request.method == "GET" and request.headers["authorization"] == "Bearer " + hub_token
        assert "cookie" not in request.headers
        reads.append(request.url.path)
        assert str(request.url).startswith(API + "/")
        if request.url.path == "/api/v1/auth/me":
            return httpx.Response(200, json=dict(id=str(user), role="borrower", is_active=True,
                                                 is_verified=True, must_change_password=False))
        assert request.url.path == "/api/v1/borrower-portal/context"
        return httpx.Response(200, json=dict(company_id=str(company), borrower_id=str(borrower),
                                             user_id=str(user)))

    async def portfolio(request):
        assert str(request.url) == API + "/api/v1/borrower-portal"
        assert request.method == "GET" and request.headers["authorization"] == "Bearer " + hub_token
        reads.append(request.url.path)
        if revoke_on_read:
            await PostgresSessionStore(pool_b, schema=schema).revoke(revoke_on_read)
        return httpx.Response(200, json=dict(company_id=str(company), borrower_id=str(borrower),
            product=None, applications=[], loans=[dict(reference="SYNTHETIC", balance_minor=12001,
                                                       status="active", schedule=[])]))

    # Block every unplanned sync request via the same in-memory transport.
    monkeypatch.setattr(httpx, "Client", partial(httpx.Client, transport=httpx.MockTransport(scope)))

    def worker(pool):
        sessions = PostgresSessionStore(pool, schema=schema)
        login = OidcLoginService(ISSUER, ISSUER+"/authorize", ISSUER+"/token", "review", CALLBACK,
            company, CentralAuthVerifier(ISSUER, "review", keys),
            PostgresOidcTransactionStore(pool, encryption_key=encryption, schema=schema),
            BackchannelCodeExchanger(ISSUER+"/token", "review", CALLBACK, httpx.MockTransport(exchange)),
            OidcIdTokenVerifier(ISSUER, "review", keys), sessions)
        app = FastAPI()
        app.include_router(auth_routes.router)
        app.include_router(borrower_portal.router)
        _bind(app, company, auth=auth_routes.AuthRouteConfig(login, sessions, PUBLIC),
              public_key=hub.public_key(), token_for=lambda t, b: hub_token
              if (t,b) == (str(company),str(borrower)) else None)
        app.state.borrower_portal = replace(app.state.borrower_portal, transport=httpx.MockTransport(portfolio))
        return app

    async with browser(worker(pool_a)) as first:
        start = await first.get("/api/v1/auth/login")
        assert start.status_code == 303
        params = httpx.URL(start.headers["location"]).params
        challenge, nonce = params["code_challenge"], params["nonce"]
        state_cookie = dict(first.cookies)
    # First worker and connection pool are gone before the callback.
    await pool_a.close()
    second_app = worker(pool_b)
    async with browser(second_app, cookies=state_cookie) as second:
        response = await second.get(CALLBACK, params={"state":params["state"],"code":"synthetic-code"})
        assert response.status_code == 303 and response.headers["location"] == PUBLIC + "/borrower/"
        cookie = next(c for c in response.headers.get_list("set-cookie") if c.startswith(auth_routes.SESSION_COOKIE+"="))
        assert all(flag in cookie for flag in ("HttpOnly", "Secure", "SameSite=strict", "Path=/"))
        assert hub_token not in response.text and hub_token not in cookie
        saved = dict(second.cookies)
        response = await second.get(PORTAL)
        assert response.status_code == 200 and response.json()["loans"][0]["balance_minor"] == 12001
        assert "no-store" in response.headers["cache-control"]
        csrf = response.json()["csrf"]
    async with browser(second_app, cookies=state_cookie) as replay:
        assert (await replay.get(CALLBACK, params={"state":params["state"],"code":"replayed"})).status_code == 401
        assert exchanged == ["synthetic-code"]

    # A newly constructed gateway and a separate pool recover the real stored session.
    third_app = worker(await make_pool())
    async with browser(third_app, cookies=saved) as third:
        assert (await third.get("/api/v1/auth/session")).json() == {"authenticated":True}
        assert (await third.get(PORTAL)).status_code == 200
        assert (await third.post("/api/v1/auth/logout", headers={"x-csrf-token":"bad"})).status_code == 403

    # An opaque, valid cookie belonging to another tenant must not authorize or revoke it.
    now = int(time.time())
    foreign = await PostgresSessionStore(pool_b, schema=schema).issue(tenant_id=other_tenant,
          claims=CentralAccessClaims(iss=ISSUER, aud="review", sub=str(other_subject), sid=str(uuid4()),
                                    iat=now, exp=now+600, token_use="access"))
    before = len(reads)
    async with browser(third_app, cookies={auth_routes.SESSION_COOKIE:foreign.session_token,
                                           "__Host-batlokoa_csrf": foreign.csrf_token}) as stranger:
        assert (await stranger.get("/api/v1/auth/session")).json() == {"authenticated":False}
        assert (await stranger.get(PORTAL)).status_code == 403
        assert (await stranger.post("/api/v1/auth/logout",
                    headers={"x-csrf-token":foreign.csrf_token})).status_code == 401
    assert len(reads) == before
    assert await PostgresSessionStore(pool_b, schema=schema).resolve(foreign.session_token) is not None

    # Revoke in a separate pool during a deliberately interrupted private response.
    revoke_on_read = saved[auth_routes.SESSION_COOKIE]
    async with browser(third_app, cookies=saved) as third:
        response = await third.get(PORTAL)
        assert response.status_code == 401 and "SYNTHETIC" not in response.text
        assert (await third.post("/api/v1/auth/logout", headers={"x-csrf-token":csrf})).status_code == 401
    async with browser(second_app, cookies=saved) as stale:
        assert (await stale.get("/api/v1/auth/session")).json() == {"authenticated":False}
        assert (await stale.get(PORTAL)).status_code == 401
    # No returned live links or secrets; DB is synthetic and discarded after the run.
    rows = await admin.fetch(f'SELECT token_sha256, csrf_sha256 FROM "{schema}".customer_sessions')
    assert all(row["token_sha256"] != revoke_on_read and row["csrf_sha256"] != csrf for row in rows)


@pytest.mark.asyncio
async def test_staff_login_restart_denial_logout_and_storage_outage():
    schema = "integrated_staff_" + uuid4().hex
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')
        try:
            def connect():
                return psycopg.connect(URL, options=f"-c search_path={schema} -c statement_timeout=5000")
            with connect() as conn:
                conn.execute(Path("backend/app/staff_session_schema.sql").read_text())
            keys = {"review":secrets.token_bytes(32)}
            company, branch, user = uuid4(), uuid4(), uuid4()
            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            token = jwt.encode(dict(user_id=str(user), token_type="access", session_jti="review",
                                    exp=int(time.time())+600),key,algorithm="RS256")
            change_during_verify = ""
            def upstream(request):
                assert str(request.url).startswith(API + "/")
                if request.url.path == "/api/v1/auth/login":
                    assert request.method == "POST"
                    return httpx.Response(200, json=dict(token_type="bearer", access_token=token))
                assert request.method == "GET" and request.url.path == "/api/v1/auth/me"
                assert request.headers["authorization"] == "Bearer " + token
                if change_during_verify:
                    PostgresStaffSessionStore(connect, keys=keys, active_key_id="review").revoke(change_during_verify)
                return httpx.Response(200, json=dict(id=str(user),role="loan_officer",is_active=True,
                    is_verified=True,must_change_password=False,memberships=[dict(company_id=str(company),
                    branch_id=str(branch),role="loan_officer",is_active=True)]))
            with httpx.Client(transport=httpx.MockTransport(upstream),trust_env=False) as client:
                def worker(tenant=company, connection=connect):
                    store = PostgresStaffSessionStore(connection,keys=keys,active_key_id="review")
                    verifier = LoanHubStaffVerifier(origin=API, public_key=key.public_key(),
                        batlokoa_company_id=tenant, client=client, company_lending=True)
                    app = FastAPI()
                    app.state.lending_mode = "read"
                    app.state.staff_login_config = staff_login_routes.StaffLoginConfig(PUBLIC,API,verifier,store,client)
                    app.include_router(staff_login_routes.router)
                    _bind(app,tenant)
                    return app, store
                async with browser(worker()[0]) as first:
                    response = await first.post("/api/v1/staff/login",json={"phone":"00000000",
                                                                           "password":"synthetic-fixture"})
                    assert response.status_code == 200 and token not in response.text
                    cookie = next(c for c in response.headers.get_list("set-cookie")
                                  if c.startswith(staff_login_routes.COOKIE+"="))
                    assert all(flag in cookie for flag in ("HttpOnly","Secure","SameSite=strict"))
                    saved = dict(first.cookies)
                session, csrf = saved[staff_login_routes.COOKIE], saved[staff_login_routes.CSRF_COOKIE]
                app, store = worker()
                async with browser(app,cookies=saved) as second:
                    assert (await second.get("/api/v1/staff/session")).status_code == 200
                    assert (await second.post("/api/v1/staff/logout",headers={"x-csrf-token":"bad"})).status_code == 403
                    assert store.resolve(session) is not None
                    def unavailable():
                        raise psycopg.OperationalError("synthetic private database error")
                    async with browser(worker(connection=unavailable)[0],cookies=saved) as outage:
                        for result in (await outage.get("/api/v1/staff/session"),
                                       await outage.post("/api/v1/staff/logout",headers={"x-csrf-token":csrf})):
                            assert result.status_code == 503 and "private" not in result.text
                            assert "set-cookie" not in result.headers
                    assert store.resolve(session) is not None
                    assert (await second.post("/api/v1/staff/logout",headers={"x-csrf-token":csrf})).status_code == 200
                async with browser(worker()[0],cookies=saved) as stale:
                    assert (await stale.get("/api/v1/staff/session")).status_code == 401
                async with browser(worker()[0]) as fresh:
                    assert (await fresh.post("/api/v1/staff/login",json={"phone":"00000000",
                                    "password":"synthetic-fixture"})).status_code == 200
                    fresh_cookies = dict(fresh.cookies)
                async with browser(worker(uuid4())[0],cookies=fresh_cookies) as other:
                    assert (await other.get("/api/v1/staff/session")).status_code == 401
                async with browser(worker()[0]) as online:
                    assert (await online.post("/api/v1/staff/login",json={"phone":"00000000",
                                     "password":"synthetic-fixture"})).status_code == 200
                    change_during_verify = online.cookies[staff_login_routes.COOKIE]
                    assert (await online.get("/api/v1/staff/session")).status_code == 401
        finally:
            admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
