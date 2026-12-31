"""Synthetic two-worker HTTP boundary tests against the disposable local database.

Only invoked by the isolated runner. Existing source stores, signed mock tokens,
and staged gateway routes are used, not a fake session resolver.
"""
import base64
import asyncio
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from functools import partial
import hashlib
import json
import os
import re
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import tempfile
from types import SimpleNamespace
import time
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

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
from backend.app.loanhub_identity_verifier import LoanHubIdentityVerifier
from backend.app.loanhub_grant_broker import BorrowerAccountEvidence
from backend.app.loanhub_staff_verifier import LoanHubStaffVerifier
from backend.app.oidc_id_token import OidcIdTokenVerifier
from backend.app.oidc_login import OidcLoginService
from backend.app.oidc_token_exchange import BackchannelCodeExchanger
from backend.app.oidc_transaction_store import PostgresOidcTransactionStore
from backend.app.sessions import PostgresSessionStore
from backend.app.staff_session_store import PostgresStaffSessionStore
from loanhub.gateway import API, PUBLIC, _bind
from loanhub.borrower_vault import PersistentBorrowerVault, VaultUnavailable
from tls_review_material import grant_fixture_customer_runtime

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
        for name in ("001_customer_account_links", "002_customer_sessions", "003_oidc_login_transactions", "004_customer_grants"):
            await admin.execute(Path("backend/migrations", name+".sql").read_text()
                                .replace('"public".', f'"{schema}".'))
        yield schema, pool, admin
    finally:
        for item in pools:
            await item.close()
        await admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await admin.close()


@pytest_asyncio.fixture
async def restricted_runtime(local_database):
    """Ephemeral NOINHERIT runtime role, never the migration/provisioning owner.

    SQL executes only against the private socket created by the review script.
    This is a role rehearsal, NOT a migration or a recipe to run on production.
    SELECT FOR SHARE needs an UPDATE privilege on the link relation in
    PostgreSQL. The RLS UPDATE policy allows row locking but denies *every*
    changed link row; the role has no INSERT or DELETE permission on links.
    """
    schema, _, admin = local_database
    role = "integrated_runtime_" + uuid4().hex
    ident = f'"{role}"'
    prefix = f'"{schema}".'
    pools = []
    await admin.execute(f"CREATE ROLE {ident} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS")
    try:
        await grant_fixture_customer_runtime(admin, schema, role)

        async def make_pool():
            pool = await asyncpg.create_pool(URL, user=role, min_size=1, max_size=3)
            pools.append(pool)
            async with pool.acquire() as conn:
                assert await conn.fetchval("SELECT current_user") == role
            return pool

        def connect():
            return psycopg.connect(URL, user=role)

        yield SimpleNamespace(role=role, make_pool=make_pool, connect=connect)
    finally:
        for item in pools:
            await item.close()
        await admin.execute(f"DROP POLICY IF EXISTS fixture_runtime_read ON {prefix}customer_account_links")
        await admin.execute(f"DROP POLICY IF EXISTS fixture_runtime_lock ON {prefix}customer_account_links")
        # The role is randomly named, created only in this disposable cluster.
        await admin.execute(f"DROP OWNED BY {ident}")
        await admin.execute(f"DROP ROLE {ident}")


@pytest.mark.asyncio
async def test_integrated_grant_schema_preflight(local_database):
    """Old staging gate misses the fourth migration; exact semantic probe must not."""
    from backend.app.staging_schema_preflight import inspect_staging_schema
    from loanhub.persistence_preflight import inspect_persistence_schema

    schema, make_pool, admin = local_database
    pool = await make_pool()
    assert (await inspect_persistence_schema(pool, schema=schema)).ready
    await admin.execute(f'DROP TABLE "{schema}".customer_grants')
    assert (await inspect_staging_schema(pool, schema=schema)).ready
    missing = await inspect_persistence_schema(pool, schema=schema)
    assert missing.catalog_available and not missing.ready
    assert missing.missing_relations == ("customer_grants",)
    await admin.execute(Path("backend/migrations", "004_customer_grants.sql").read_text()
                        .replace('"public".', f'"{schema}".'))
    assert (await inspect_persistence_schema(pool, schema=schema)).ready
    # Renaming an otherwise correct constraint is harmless; a same-name
    # but wrong key is not. A wrong schema/target or nullable ciphertext
    # must never pass based on names.
    await admin.execute(f'ALTER TABLE "{schema}".customer_grants RENAME CONSTRAINT customer_grants_pkey TO fixture_pk')
    assert (await inspect_persistence_schema(pool, schema=schema)).ready
    await admin.execute(f'ALTER TABLE "{schema}".customer_grants DROP CONSTRAINT fixture_pk')
    await admin.execute(f'ALTER TABLE "{schema}".customer_grants ADD CONSTRAINT customer_grants_pkey PRIMARY KEY (central_sid)')
    await admin.execute(f'ALTER TABLE "{schema}".customer_grants ALTER COLUMN encrypted_payload DROP NOT NULL')
    await admin.execute(f'ALTER TABLE "{schema}".customer_grants DROP CONSTRAINT customer_grants_link_id_fkey')
    await admin.execute(f'''ALTER TABLE "{schema}".customer_grants
                            ADD CONSTRAINT customer_grants_link_id_fkey
                            FOREIGN KEY (link_id) REFERENCES "{schema}".customer_sessions(id) ON DELETE CASCADE''')
    wrong = await inspect_persistence_schema(pool, schema=schema)
    assert wrong.catalog_available and not wrong.ready
    assert "customer_grants.encrypted_payload" in wrong.invalid_columns
    assert "customer_grants:p(link_id,central_sid)" in wrong.missing_keys
    assert "customer_grants:f(link_id)" in wrong.missing_keys


@pytest.mark.asyncio
async def test_linked_runtime_role_denies_link_and_auth_schema_mutation(local_database, restricted_runtime):
    """Catalog and permission rehearsal with separate trusted provisioning identity."""
    from loanhub.persistence_preflight import inspect_persistence_schema, inspect_runtime_permissions

    schema, make_pool, admin = local_database
    pool = await restricted_runtime.make_pool()
    owner_pool = await make_pool()
    company, borrower, subject = (uuid4() for _ in range(3))
    await PostgresCustomerLinkStore(owner_pool, schema=schema).bind_once(
        issuer=ISSUER, subject=str(subject), tenant_id=company, borrower_id=borrower,
        proof_id="fixture-proof", consent_reference="fixture-consent")
    assert (await inspect_persistence_schema(pool, schema=schema)).ready
    async def permissions(expected=restricted_runtime.role):
        return await inspect_runtime_permissions(pool, schema=schema, expected_role=expected)

    report = await permissions()
    assert report.ready, report
    assert "expected_identity" in (await permissions("synthetic_wrong_role")).unsafe_role
    owner_report = await inspect_runtime_permissions(owner_pool, schema=schema,
                                                     expected_role=restricted_runtime.role)
    assert not owner_report.ready and "superuser" in owner_report.unsafe_role

    # Verify actual effective drift, including grants to PUBLIC and role
    # membership even when NOINHERIT is set. No borrower row is read by
    # the probe. All changes are reverted inside this disposable fixture.
    prefix = f'"{schema}".'
    ident = f'"{restricted_runtime.role}"'
    drift_cases = (
        (f'GRANT SELECT (proof_sha256) ON {prefix}customer_account_links TO {ident}',
         f'REVOKE SELECT (proof_sha256) ON {prefix}customer_account_links FROM {ident}',
         "excess_access", "customer_account_links.proof_sha256:select"),
        (f'GRANT SELECT (id) ON {prefix}customer_account_link_events TO PUBLIC',
         f'REVOKE SELECT (id) ON {prefix}customer_account_link_events FROM PUBLIC',
         "excess_access", "customer_account_link_events.id:select"),
        (f'GRANT TRIGGER ON {prefix}customer_grants TO {ident}',
         f'REVOKE TRIGGER ON {prefix}customer_grants FROM {ident}',
         "excess_access", "customer_grants:trigger"),
        (f'GRANT SELECT (id) ON {prefix}customer_account_links TO {ident} WITH GRANT OPTION',
         f'REVOKE GRANT OPTION FOR SELECT (id) ON {prefix}customer_account_links FROM {ident}',
         "excess_access", "customer_account_links.id:delegate"),
        (f'ALTER TABLE {prefix}customer_grants ADD COLUMN synthetic_unreviewed_column text',
         f'ALTER TABLE {prefix}customer_grants DROP COLUMN synthetic_unreviewed_column',
         "excess_access", "customer_grants:unreviewed_column"),
        (f'REVOKE UPDATE (encrypted_payload) ON {prefix}customer_grants FROM {ident}',
         f'GRANT UPDATE (encrypted_payload) ON {prefix}customer_grants TO {ident}',
         "missing_access", "customer_grants.encrypted_payload:update"),
        (f'ALTER TABLE {prefix}customer_account_links DISABLE ROW LEVEL SECURITY',
         f'ALTER TABLE {prefix}customer_account_links ENABLE ROW LEVEL SECURITY',
         "inactive_rls", "customer_account_links"),
    )
    for change, undo, field, code in drift_cases:
        await admin.execute(change)
        try:
            failed = await permissions()
            assert not failed.ready and code in getattr(failed, field), failed
        finally:
            await admin.execute(undo)
        restored = await permissions()
        assert restored.ready, restored
    extra_role = '"fixture_no_privileges_' + uuid4().hex + '"'
    await admin.execute(f'CREATE ROLE {extra_role} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS')
    try:
        await admin.execute(f'GRANT {extra_role} TO {ident}')
        assert "member_of_role" in (await permissions()).unsafe_role
    finally:
        await admin.execute(f'REVOKE {extra_role} FROM {ident}')
        await admin.execute(f'DROP ROLE {extra_role}')
    assert (await permissions()).ready

    async with pool.acquire() as conn:
        attrs = await conn.fetchrow("""SELECT rolsuper, rolcreatedb, rolcreaterole, rolbypassrls, rolinherit
                                      FROM pg_catalog.pg_roles WHERE rolname=current_user""")
        assert not any(attrs.values())
        assert not await conn.fetchval("SELECT has_schema_privilege(current_user,$1,'CREATE')", schema)
        # Both session/vault locking and read-only access to the relevant link
        # are allowed, with no permission to inspect the approval proofs.
        assert await conn.fetchval(f'SELECT id FROM "{schema}".customer_account_links FOR SHARE')
        for statement in (
            f'SELECT proof_sha256 FROM "{schema}".customer_account_links',
            f'SELECT id FROM "{schema}".customer_account_link_events',
            f'UPDATE "{schema}".customer_account_links SET borrower_id=gen_random_uuid()',
            f'UPDATE "{schema}".customer_account_links SET revoked_at=clock_timestamp()',
            f'DELETE FROM "{schema}".customer_account_links',
            f'INSERT INTO "{schema}".customer_account_links (id) VALUES (gen_random_uuid())',
            f'UPDATE "{schema}".customer_sessions SET central_sid=gen_random_uuid()',
            f'DELETE FROM "{schema}".customer_sessions',
            f'UPDATE "{schema}".customer_central_session_revocations SET revoked_at=clock_timestamp()',
            f'DELETE FROM "{schema}".customer_central_session_revocations',
            f'UPDATE "{schema}".customer_grants SET central_sid=gen_random_uuid()',
            f'DELETE FROM "{schema}".customer_grants',
            f'ALTER TABLE "{schema}".customer_grants ADD COLUMN unauthorized text',
            f'CREATE TABLE "{schema}".unauthorized (id int)',
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute(statement)
    link = await admin.fetchrow(f'SELECT tenant_id,borrower_id,revoked_at FROM "{schema}".customer_account_links')
    assert (link["tenant_id"], link["borrower_id"], link["revoked_at"]) == (company, borrower, None)
    assert await admin.fetchval(f'SELECT count(*) FROM "{schema}".customer_grants') == 0
    assert await admin.fetchval(f'SELECT count(*) FROM "{schema}".customer_account_link_events') == 1


def assert_sealed_trust(path):
    import fcntl
    fd=os.open(path,os.O_RDONLY)
    try:
        expected=fcntl.F_SEAL_WRITE|fcntl.F_SEAL_GROW|fcntl.F_SEAL_SHRINK|fcntl.F_SEAL_SEAL
        assert fcntl.fcntl(fd,fcntl.F_GET_SEALS)&expected==expected
    finally:
        os.close(fd)


def browser(app, *, cookies=None):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=PUBLIC,
                             headers=HEADERS, follow_redirects=False, cookies=cookies)


async def review_compiled_browser(app, *, credential=None, proof=None, foreign=None, foreign_proof=None,
                                  payroll=False, staff=False, staff_lending=False, oidc_fixture=None):
    """Connect the real compiled UI to the real persistent routes over TLS.

    The original LoanHub and IdP transports are mocked by the calling test;
    neither the browser nor ASGI service has external network access. No
    synthetic credentials are written to a file or included in argv.
    """
    import uvicorn
    from starlette.staticfiles import StaticFiles
    from starlette.middleware.trustedhost import TrustedHostMiddleware

    assert os.environ.get("GITHUB_ACTIONS") == "true" and os.getuid() != 0
    for family in ("-4", "-6"):
        assert not subprocess.check_output(["ip", family, "route", "show", "default"]).strip()
    assert len(subprocess.check_output(["ip", "-o", "link", "show"]).splitlines()) == 1
    build = Path(os.environ["REVIEW_BROWSER_BUILD"]).resolve(strict=True)
    chrome = Path(os.environ["REVIEW_BROWSER_CHROME"]).resolve(strict=True)
    scripts = Path(os.environ["REVIEW_BROWSER_SCRIPTS"]).resolve(strict=True)
    # Static mounts are test-only, after the authenticated API routes. The
    # actual Caddy/Nginx routing is rehearsed separately with packaged images.
    assert sum((payroll, staff, staff_lending, oidc_fixture is not None)) <= 1
    if oidc_fixture is not None:
        assert all(value is None for value in (credential, proof, foreign, foreign_proof))
    assert all((build / name / "index.html").is_file() for name in ("company", "borrower"))
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["batlokoa.co.ls"])
    app.include_router(staff_login_routes.router)
    if payroll:
        assert (build / "payroll-review" / "index.html").is_file()
        app.mount("/__payroll_review__", StaticFiles(directory=build / "payroll-review", html=True))
    else:
        # Staff login is not enabled for borrower-only modes.
        app.mount("/borrower", StaticFiles(directory=build / "borrower", html=True))
        app.mount("/", StaticFiles(directory=build / "company", html=True))

    with tempfile.TemporaryDirectory(prefix="batlokoa-browser-") as home:
        env = {"HOME": home, "PATH": os.environ["PATH"], "LANG": "C.UTF-8", "GITHUB_ACTIONS": "true"}
        args = [str(scripts / "browser_review.sh"), str(build), str(chrome), str(scripts / "browser_review.cjs")]
        subprocess.run(["sh", *args, "--prepare-oidc-only" if oidc_fixture else "--prepare-only"],
                       env=env, check=True, timeout=30)
        if oidc_fixture is not None:
            # Two distinct logical HTTPS origins, each dispatched ONLY to its
            # own app. No external DNS, credential source or response rewriting.
            from starlette.applications import Starlette
            from starlette.routing import Host
            app = Starlette(routes=[Host("batlokoa.co.ls", app=app),
                                    Host("auth.ithute.co.ls", app=oidc_fixture.app)])
        # The runner permits port 443 only inside its disposable network
        # namespace. No alternate origin, host-header spoof or TLS bypass.
        config = uvicorn.Config(app, host="127.0.0.1", port=443, lifespan="off",
            ssl_certfile=home + "/tls/server.pem", ssl_keyfile=home + "/tls/server.key",
            access_log=False, proxy_headers=False, log_level="warning")
        service = uvicorn.Server(config)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", 443))
            serving = asyncio.create_task(service.serve(sockets=[listener]))
            process = None
            try:
                for _ in range(100):
                    if serving.done():
                        await serving
                        raise AssertionError("Isolated HTTPS gateway stopped before startup")
                    if service.started:
                        break
                    await asyncio.sleep(0.05)
                assert service.started, "Isolated HTTPS gateway not ready"
                node_args = ["node"]
                if subprocess.run(["node", "-e", 'process.exit(typeof WebSocket === "function" ? 0 : 1)'],
                                  env=env, check=False).returncode:
                    node_args.append("--experimental-websocket")
                process = await asyncio.create_subprocess_exec(*node_args, str(scripts / "browser_review.cjs"),
                    str(build), str(chrome), "--oidc-gateway" if oidc_fixture else
                    "--payroll-gateway" if payroll else "--staff-gateway" if staff else
                    "--staff-lending-gateway" if staff_lending else "--persistent-gateway",
                    env=env, cwd=home,
                    stdin=asyncio.subprocess.PIPE, start_new_session=True)
                payload = json.dumps({} if oidc_fixture else dict(credential=credential, proof=proof,
                    foreign=foreign, foreignProof=foreign_proof)).encode()
                await asyncio.wait_for(process.communicate(payload), timeout=220)
                assert process.returncode == 0, "Persistent compiled browser review failed"
            finally:
                if process is not None and process.returncode is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    await process.wait()
                service.should_exit = True
                await asyncio.wait_for(serving, timeout=15)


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
    revoke_grant_on_read = None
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
        if revoke_grant_on_read:
            assert vault().revoke(revoke_grant_on_read)
        if revoke_on_read:
            await PostgresSessionStore(pool_b, schema=schema).revoke(revoke_on_read)
        return httpx.Response(200, json=dict(company_id=str(company), borrower_id=str(borrower),
            product=None, applications=[], loans=[dict(reference="SYNTHETIC-PORTFOLIO-REVIEW", balance_minor=12001,
                status="active", schedule=[dict(number=1, due="2027-01-23", due_minor=12001,
                                                 paid_minor=0, status="pending")])]))

    # Block every unplanned sync request via the same in-memory transport.
    monkeypatch.setattr(httpx, "Client", partial(httpx.Client, transport=httpx.MockTransport(scope)))

    # The real LoanHub signature/identity verifier checks synthetic /auth/me
    # and a trusted synthetic account mapping before any grant can be stored.
    vault_keys = {"review": secrets.token_bytes(32)}
    verifier = LoanHubIdentityVerifier(base_url=API, public_key=hub.public_key(),
        resolve_borrower_mapping=lambda candidate: (str(company), str(borrower))
        if candidate == str(user) else None)
    def vault(*, readonly=False):
        connect = lambda: psycopg.connect(URL, options="-c default_transaction_read_only=on" if readonly else "")
        return PersistentBorrowerVault(connect, company=company,
            issuer=ISSUER, keys=vault_keys, active_key_id="review",
            verify_token_for=verifier, schema=schema)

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
              public_key=hub.public_key(), session_token_for=vault(readonly=True))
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
        # A valid OIDC cookie alone cannot obtain data or provision a token.
        before = len(reads)
        assert (await second.get(PORTAL)).status_code == 403
        assert len(reads) == before
        session = await PostgresSessionStore(pool_b, schema=schema).resolve(saved[auth_routes.SESSION_COOKIE])
        assert session is not None and vault().provision(session, hub_token)
        assert vault()(session).token == hub_token
        response = await second.get(PORTAL)
        assert response.status_code == 200 and response.json()["loans"][0]["balance_minor"] == 12001
        assert 0 < response.json()["expires_in"] <= 300
        assert vault()(session).expires_at < session.expires_at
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

    # An independently signed session for the same borrower does not inherit
    # the first central SID's credential, even with an otherwise valid cookie.
    now = int(time.time())
    second_sid = uuid4()
    new_grant = await PostgresSessionStore(pool_b, schema=schema).issue(tenant_id=company,
        claims=CentralAccessClaims(iss=ISSUER, aud="review", sub=str(subject), sid=str(second_sid),
                                    iat=now, exp=now+600, token_use="access"))
    second_session_cookies = {auth_routes.SESSION_COOKIE: new_grant.session_token,
                              "__Host-batlokoa_csrf": new_grant.csrf_token}
    before = len(reads)
    async with browser(third_app, cookies=second_session_cookies) as other:
        assert (await other.get("/api/v1/auth/session")).json() == {"authenticated":True}
        assert (await other.get(PORTAL)).status_code == 403
    assert len(reads) == before
    assert vault()(await PostgresSessionStore(pool_b, schema=schema).resolve(new_grant.session_token)) is None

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
    # Independently revoke the second central SID's stored grant during a
    # private read; the session remains valid, but neither worker releases it.
    revoke_on_read = ""
    second_session = await PostgresSessionStore(pool_b, schema=schema).resolve(new_grant.session_token)
    assert vault().provision(second_session, hub_token)
    revoke_grant_on_read = second_session
    async with browser(second_app, cookies=second_session_cookies) as second:
        denied = await second.get(PORTAL)
        assert denied.status_code == 403 and "SYNTHETIC" not in denied.text
        assert (await second.get("/api/v1/auth/session")).json() == {"authenticated":True}
    revoke_grant_on_read = None
    async with browser(third_app, cookies=second_session_cookies) as third:
        assert (await third.get(PORTAL)).status_code == 403
    assert not vault().provision(second_session, hub_token)
    assert vault()(second_session) is None
    # No returned live links or secrets; DB is synthetic and discarded after the run.
    rows = await admin.fetch(f'SELECT token_sha256, csrf_sha256 FROM "{schema}".customer_sessions')
    assert all(row["token_sha256"] != saved[auth_routes.SESSION_COOKIE] and row["csrf_sha256"] != csrf for row in rows)
    grants = await admin.fetch(f'SELECT encrypted_payload FROM "{schema}".customer_grants')
    assert len(grants) == 2 and all(hub_token.encode() not in row["encrypted_payload"] for row in grants)

    if os.environ.get("REVIEW_BROWSER_BUILD"):
        # A fresh signed callback creates a new central SID in the real store.
        # No automatic issuance: the test operator explicitly provides verified
        # short-lived synthetic evidence to the existing vault provision method.
        sid = uuid4()
        callback_app = worker(await make_pool())
        async with browser(callback_app) as login_client:
            start = await login_client.get("/api/v1/auth/login")
            assert start.status_code == 303
            params = httpx.URL(start.headers["location"]).params
            challenge, nonce = params["code_challenge"], params["nonce"]
            finished = await login_client.get(CALLBACK, params={"state":params["state"], "code":"synthetic-browser"})
            assert finished.status_code == 303 and finished.headers["location"] == PUBLIC + "/borrower/"
            credential = login_client.cookies[auth_routes.SESSION_COOKIE]
            proof = login_client.cookies["__Host-batlokoa_csrf"]
        sessions = PostgresSessionStore(pool_b, schema=schema)
        active = await sessions.resolve(credential)
        assert active is not None and active.central_sid == sid and vault().provision(active, hub_token)
        # Serve from a new worker, not the instance that issued the login.
        before = len(reads)
        await review_compiled_browser(worker(await make_pool()), credential=credential, proof=proof,
            foreign=foreign.session_token, foreign_proof=foreign.csrf_token)
        assert len(reads) > before and await sessions.resolve(credential) is None
        assert vault()(active) is None
        assert await sessions.resolve(foreign.session_token) is not None
        print("Persistent compiled browser: real gateway, signed callback-issued session, encrypted grant, foreign tenant denial and durable logout/replay passed")


@pytest.mark.asyncio
async def test_persistent_vault_encryption_scope_rotation_expiry_and_outage(local_database):
    schema, make_pool, admin = local_database
    pool = await make_pool()
    links = PostgresCustomerLinkStore(pool, schema=schema)
    sessions = PostgresSessionStore(pool, schema=schema)
    tenant, borrower, subject, another = (uuid4() for _ in range(4))
    await links.bind_once(issuer=ISSUER, subject=str(subject), tenant_id=tenant,
        borrower_id=borrower, proof_id="synthetic-proof", consent_reference="synthetic-consent")
    await links.bind_once(issuer=ISSUER, subject=str(another), tenant_id=tenant,
        borrower_id=another, proof_id="synthetic-proof-2", consent_reference="synthetic-consent-2")
    async def issue(sub=subject, sid=None):
        now = int(time.time())
        grant = await sessions.issue(tenant_id=tenant, claims=CentralAccessClaims(
            iss=ISSUER, aud="review", sub=str(sub), sid=str(sid or uuid4()),
            iat=now, exp=now+600, token_use="access"))
        return await sessions.resolve(grant.session_token)
    session, second, other = await issue(), await issue(), await issue(another)
    keys = {"old": secrets.token_bytes(32), "new": secrets.token_bytes(32)}
    token = "synthetic-credential-" + secrets.token_urlsafe(32)
    other_token = "synthetic-other-credential-" + secrets.token_urlsafe(32)
    mode = "valid"
    def proof(value, company, client):
        assert company == str(tenant)
        if (value, client) not in ((token, str(borrower)), (other_token, str(another))):
            return None
        now = datetime.now(timezone.utc)
        return BorrowerAccountEvidence(
            str(tenant), str(client) if mode != "wrong_borrower" else str(uuid4()),
            "borrower" if mode != "staff" else "company_admin",
            mode != "inactive", mode != "revoked",
            now - timedelta(seconds=20) if mode == "stale" else now,
            now - timedelta(seconds=1) if mode == "expired" else now+timedelta(minutes=10))
    def vault(*, key="old", ring=keys, company=tenant, issuer=ISSUER,
              connection=lambda: psycopg.connect(URL)):
        return PersistentBorrowerVault(connection, company=company, issuer=issuer,
            keys=ring, active_key_id=key, verify_token_for=proof, schema=schema)

    first = vault()
    for mode in ("wrong_borrower", "staff", "inactive", "revoked", "stale", "expired"):
        assert not first.provision(session, token)
    mode = "valid"
    assert not first.provision(replace(session, central_sid=uuid4()), token)
    assert not first.provision(replace(session, context=replace(session.context, auth_subject="other")), token)
    assert not first.provision(session, "bad token")
    assert first.provision(session, token)
    assert not first.provision(session, token)
    assert first(session).token == token
    assert first(second) is None and first(other) is None
    assert vault(company=uuid4())(session) is None
    assert vault(issuer="https://other.example.invalid")(session) is None

    row = await admin.fetchrow(f'SELECT * FROM "{schema}".customer_grants WHERE central_sid=$1', session.central_sid)
    raw, expiry = bytes(row["encrypted_payload"]), row["expires_at"]
    assert raw.startswith(b"BFS1:old:") and token.encode() not in raw
    assert expiry <= datetime.now(timezone.utc) + timedelta(minutes=5)
    # Old keys remain usable across independent gateway instances while new
    # issuance uses the new active key. A retired/missing key fails closed.
    rotating = vault(key="new")
    assert rotating(session).token == token and rotating.provision(second, token)
    assert vault(key="new", ring={"new":keys["new"]})(second).token == token
    with pytest.raises(VaultUnavailable):
        vault(key="new", ring={"new":keys["new"]})(session)
    assert await admin.fetchval(f'SELECT encrypted_payload FROM "{schema}".customer_grants WHERE central_sid=$1',
                                second.central_sid) != raw

    # Ciphertext cannot be transplanted to a different central session even
    # with the same borrower and key. A widened expiry is authenticated too.
    query = f'UPDATE "{schema}".customer_grants SET encrypted_payload=$1,expires_at=$2 WHERE central_sid=$3'
    await admin.execute(query, raw, expiry, second.central_sid)
    assert rotating(second) is None
    await admin.execute(query, raw, expiry+timedelta(seconds=20), session.central_sid)
    assert rotating(session) is None
    flipped = raw[:-1] + bytes([raw[-1] ^ 1])
    await admin.execute(query, flipped, expiry, session.central_sid)
    assert rotating(session) is None
    await admin.execute(query, raw, expiry, session.central_sid)
    assert rotating(session).token == token
    # Cross-borrower ciphertext substitution is also denied.
    assert rotating.provision(other, other_token)
    other_row = await admin.fetchrow(f'SELECT * FROM "{schema}".customer_grants WHERE central_sid=$1', other.central_sid)
    await admin.execute(query, raw, expiry, other.central_sid)
    assert rotating(other) is None
    await admin.execute(query, other_row["encrypted_payload"], other_row["expires_at"], other.central_sid)
    assert rotating(other).token == other_token
    # DB expiry rejects even correctly encrypted content.
    await admin.execute(query, raw, datetime.now(timezone.utc)-timedelta(seconds=1), session.central_sid)
    assert rotating(session) is None
    await admin.execute(query, raw, expiry, session.central_sid)

    def missing_database():
        raise psycopg.OperationalError("synthetic private diagnostic")
    with pytest.raises(VaultUnavailable, match="storage unavailable") as error:
        vault(connection=missing_database)(session)
    assert "private diagnostic" not in str(error.value)
    assert rotating(session).token == token
    # Durable central revocation invalidates the vault without touching its
    # ciphertext; no operator can reissue a credential for that same SID.
    assert await sessions.revoke_central_session(session.central_sid) == 1
    assert rotating(session) is None
    assert not rotating.provision(session, token)
    # Link revocation invalidates even a still-present grant.
    assert await links.revoke_self(issuer=ISSUER, subject=str(another), tenant_id=tenant,
                                   reason="Synthetic review revocation")
    assert rotating(other) is None and not rotating.provision(other, other_token)


@contextmanager
def restricted_staff_runtime(schema):
    """Dedicated synthetic staff role; never use this fixture on a real database."""
    from loanhub.persistence_preflight import inspect_staff_runtime
    role = "fixture_staff_runtime_" + uuid4().hex
    ident, prefix = f'"{role}"', f'"{schema}".'
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')
        admin.execute(f"CREATE ROLE {ident} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS")
        # The entire cluster/database is freshly created by the CI runner.
        # TEMP is normally granted to PUBLIC; remove and restore only that
        # synthetic database privilege while rehearsing the actual staff role.
        public_temp = admin.execute('''
            SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_database d,
                LATERAL pg_catalog.aclexplode(COALESCE(d.datacl,pg_catalog.acldefault('d',d.datdba))) acl
                WHERE d.datname=current_database() AND acl.grantee=0 AND acl.privilege_type='TEMPORARY')
        ''').fetchone()[0]
        try:
            if public_temp:
                admin.execute('REVOKE TEMP ON DATABASE "batlokoa_review" FROM PUBLIC')
            options = f"-c search_path=pg_catalog,{schema} -c statement_timeout=5000"
            # Unqualified CREATE in this migration must target the intended
            # schema, not pg_catalog. The runtime connection uses the safe path.
            with psycopg.connect(URL, options=f"-c search_path={schema}") as migration:
                migration.execute(Path("backend/app/staff_session_schema.sql").read_text())
            admin.execute(f'GRANT USAGE ON SCHEMA "{schema}" TO {ident}')
            admin.execute(f'''
                GRANT SELECT (session_digest,key_id,nonce,encrypted_record,expires_at),
                      INSERT (session_digest,key_id,nonce,encrypted_record,issued_at,expires_at),
                      DELETE ON {prefix}staff_gateway_sessions TO {ident}
            ''')
            def connect():
                return psycopg.connect(URL, user=role, options=options)
            report = inspect_staff_runtime(connect, schema=schema, expected_role=role)
            assert report.ready, report
            yield SimpleNamespace(connect=connect, role=role, admin=admin)
        finally:
            admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
            admin.execute(f'DROP OWNED BY {ident}')
            admin.execute(f'DROP ROLE {ident}')
            if public_temp:
                admin.execute('GRANT TEMP ON DATABASE "batlokoa_review" TO PUBLIC')


@pytest.mark.asyncio
async def test_staff_login_restart_denial_logout_and_storage_outage():
    schema = "integrated_staff_" + uuid4().hex
    with restricted_staff_runtime(schema) as runtime:
        from loanhub.persistence_preflight import inspect_staff_runtime
        connect = runtime.connect
        report = inspect_staff_runtime(connect, schema=schema, expected_role=runtime.role)
        assert report.ready, report
        ident, prefix = f'"{runtime.role}"', f'"{schema}".'
        # Show actual privilege drift is detected, not just the presence of
        # the expected GRANT. Restore the temporary fixture ACL before use.
        runtime.admin.execute(f'GRANT UPDATE (expires_at) ON {prefix}staff_gateway_sessions TO {ident}')
        try:
            drift = inspect_staff_runtime(connect, schema=schema, expected_role=runtime.role)
            assert not drift.ready and "expires_at:update" in drift.excess_access, drift
        finally:
            runtime.admin.execute(f'REVOKE UPDATE (expires_at) ON {prefix}staff_gateway_sessions FROM {ident}')
        def wrong_path():
            return psycopg.connect(URL, user=runtime.role, options=f"-c search_path=public,{schema}")
        drift = inspect_staff_runtime(wrong_path, schema=schema, expected_role=runtime.role)
        assert not drift.ready and "search_path" in drift.invalid_binding, drift
        for query in (
            'CREATE TEMP TABLE staff_gateway_sessions (session_digest bytea)',
            f'CREATE TABLE {prefix}unauthorized (id int)',
            f'ALTER TABLE {prefix}staff_gateway_sessions ADD COLUMN unsafe text',
            f'TRUNCATE {prefix}staff_gateway_sessions',
            f'UPDATE {prefix}staff_gateway_sessions SET expires_at=clock_timestamp()',
            f'SELECT issued_at FROM {prefix}staff_gateway_sessions',
        ):
            with connect() as conn:
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    with conn.transaction():
                        conn.execute(query)
        assert inspect_staff_runtime(connect, schema=schema, expected_role=runtime.role).ready
        keys = {"review":secrets.token_bytes(32)}
        company, branch, user = uuid4(), uuid4(), uuid4()
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        def signed_token(ttl):
            return jwt.encode(dict(user_id=str(user), token_type="access", session_jti="review",
                                   exp=int(time.time())+ttl),key,algorithm="RS256")
        token = signed_token(600)
        short_access = ""
        change_during_verify = ""
        def upstream(request):
            assert str(request.url).startswith(API + "/")
            if request.url.path == "/api/v1/auth/login":
                assert request.method == "POST"
                return httpx.Response(200, json=dict(token_type="bearer", access_token=token))
            assert request.method == "GET" and request.url.path == "/api/v1/auth/me"
            assert request.headers["authorization"] in ("Bearer " + token, "Bearer " + short_access)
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
                status = await second.get("/api/v1/staff/session")
                assert status.status_code == 200 and 0 < status.json()["expires_in"] <= 600
                assert token not in status.text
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
            # The returned display lease is limited by both the stored
            # session lifetime and the verified signed credential lifetime.
            short_access = signed_token(30)
            for grant, ttl in ((token, 30), (short_access, 600)):
                short_session, short_csrf = store.issue(grant, ttl)
                short_cookies = {staff_login_routes.COOKIE:short_session,
                                 staff_login_routes.CSRF_COOKIE:short_csrf}
                async with browser(worker()[0], cookies=short_cookies) as short:
                    status = await short.get("/api/v1/staff/session")
                    assert status.status_code == 200
                    assert 0 < status.json()["expires_in"] <= 30 and grant not in status.text
                store.revoke(short_session)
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


@pytest.mark.asyncio
async def test_independent_staff_factory_without_attendance_release(monkeypatch):
    """Exercise the actual staged factory, not a legacy attendance bootstrap."""
    import importlib.util
    from unittest.mock import patch
    from cryptography.hazmat.primitives import serialization
    from backend.app import main as original_main
    from loanhub.gateway import create_app
    from loanhub.staff_runtime import (ApprovedStaffRegistration, prepare_staff_config,
                                       inspect_independent_staff_storage)
    from loanhub.budget import PATH as BUDGET
    schema = "independent_staff_" + uuid4().hex
    with restricted_staff_runtime(schema) as runtime:
        company, branch, user, foreign = uuid4(), uuid4(), uuid4(), uuid4()
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = key.public_key()
        fingerprint = hashlib.sha256(public.public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
        plan = ApprovedStaffRegistration(company, PUBLIC, API, fingerprint, schema, runtime.role,
            True, True, client_directory_reviewed=True)
        keys = {"synthetic": secrets.token_bytes(32)}
        connections = []
        def connect():
            connections.append(True)
            return runtime.connect()
        def store():
            return PostgresStaffSessionStore(connect, keys=keys, active_key_id="synthetic")
        env = {"LOANHUB_BATLOKOA_COMPANY_ID": str(company)}
        access = jwt.encode(dict(user_id=str(user), token_type="access", session_jti="review",
                                 exp=int(time.time())+600), key, algorithm="RS256")
        current_tenant, calls = company, []
        def upstream(request):
            assert str(request.url).startswith(API + "/")
            calls.append((request.method, request.url.path))
            if request.url.path == "/api/v1/auth/login":
                assert request.method == "POST"
                return httpx.Response(200, json={"token_type":"bearer","access_token":access})
            assert request.method == "GET" and request.url.path == "/api/v1/auth/me"
            assert request.headers["authorization"] == "Bearer "+access
            return httpx.Response(200, json=dict(id=str(user), role="loan_officer", is_active=True,
                is_verified=True, must_change_password=False, memberships=[dict(company_id=str(current_tenant),
                branch_id=str(branch), role="loan_officer", is_active=True)]))
        with patch.dict(os.environ, env, clear=True), httpx.Client(
                transport=httpx.MockTransport(upstream), trust_env=False) as client:
            storage = store()
            inert = prepare_staff_config(company, plan, public, storage, os.environ)
            assert not connections and not calls and inert.store is storage
            assert inspect_independent_staff_storage(company, plan, inert, os.environ).ready
            assert not inspect_independent_staff_storage(company, replace(plan,expected_role="wrong_fixture"),
                                                       inert, os.environ).ready
            for overrides in (
                dict(staff_registration=None),
                dict(staff_registration=replace(plan, company=foreign)),
                dict(staff_registration=replace(plan, loanhub_key_sha256="0"*64)),
                dict(staff_registration=replace(plan, persistent_session_policy_reviewed=False)),
                dict(staff_public_key=None),
                dict(staff_sessions=None),
                dict(staff_sessions=staff_login_routes.StagingStaffSessionStore()),
            ):
                with pytest.raises(ValueError):
                    create_app(**{**dict(staff_registration=plan, staff_public_key=public,
                                         staff_sessions=storage), **overrides})
            with patch.dict(os.environ, {"BATLOKOA_ATTENDANCE_MODE":"reviewed_production"}):
                with pytest.raises(ValueError):
                    create_app(staff_registration=plan, staff_public_key=public, staff_sessions=storage)

            def worker():
                # Each fresh module executes the real upstream router assembly
                # with only the explicit tenant set, emulating a separate process.
                # Replace the cached module app in this private test only.
                spec = importlib.util.spec_from_file_location(
                    "backend.app._independent_staff_review", original_main.__file__)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                monkeypatch.setattr(original_main, "app", module.app)
                candidate = store()
                before = len(connections), len(calls)
                app = create_app(staff_registration=plan, staff_public_key=public, staff_sessions=candidate)
                assert app is module.app and (len(connections),len(calls)) == before
                cfg = app.state.staff_login_config
                assert cfg.store is candidate and cfg.client is None and cfg.verifier._client is None
                assert cfg.verifier._use_staff_context is False and cfg.verifier._allow_unverified_company_owner is False
                assert app.state.lending_mode == "read"
                assert not getattr(app.state, "staff_attendance_enabled", False)
                assert not getattr(app.state, "staff_account_creation_enabled", False)
                assert app.state.staff_client_directory_enabled is True
                assert app.state.staff_client_directory._client is None
                assert not getattr(app.state, "staff_registration_identity_review_enabled", False)
                assert not getattr(app.state, "borrower_portal", None)
                assert sum(getattr(route, "path", None) == BUDGET for route in app.routes) == 1
                with pytest.raises(ValueError):
                    create_app(staff_registration=plan, staff_public_key=public, staff_sessions=candidate)
                # Private test-only synthetic upstream after the public gate.
                # This transport is never admitted/installed by the factory.
                cfg.client = client
                cfg.verifier._client = client
                return app

            first = worker()
            async with browser(first) as online:
                credentials = {"phone":"00000000","password":"synthetic-fixture"}
                logged = await online.post("/api/v1/staff/login",json=credentials)
                assert logged.status_code == 200 and access not in logged.text
                saved = dict(online.cookies)
                csrf = saved[staff_login_routes.CSRF_COOKIE]
                headers = {"x-csrf-token":csrf}
                scope = await online.post("/api/v1/staff/lending/access",json={},headers=headers)
                assert scope.status_code == 200, scope.text
                assert scope.json()["write"] is False and scope.json()["cash"] is False
                assert scope.json()["create_staff"] is False
                for path, body in (
                    ("/api/v1/staff/attendance/clock-in",dict(branch_id=str(branch),
                     latitude=0.0,longitude=0.0,accuracy_m=1.0,captured_at=datetime.now(timezone.utc).isoformat())),
                    ("/api/v1/staff/clients/register",{}),
                    ("/api/v1/loans/applications",{}),
                    ("/api/v1/payments/intents",{}),
                ):
                    response = await online.post(path,json=body,headers=headers)
                    assert response.status_code == 503, (path,response.status_code)
            async with browser(worker(),cookies=saved) as restarted:
                assert (await restarted.get("/api/v1/staff/session")).status_code == 200
                assert (await restarted.post("/api/v1/staff/logout",headers=headers)).status_code == 200
            async with browser(worker(),cookies=saved) as replay:
                assert (await replay.get("/api/v1/staff/session")).status_code == 401
            current_tenant = foreign
            async with browser(worker()) as wrong:
                denied = await wrong.post("/api/v1/staff/login",json=credentials)
                assert denied.status_code == 401 and not wrong.cookies
            assert set(calls) == {("POST","/api/v1/auth/login"),("GET","/api/v1/auth/me")}
            with runtime.connect() as conn:
                assert conn.execute("SELECT count(*) FROM staff_gateway_sessions").fetchone()[0] == 0


def test_staff_mount_bootstrap_is_inert_and_pins_database_transport(monkeypatch):
    """Review actual mount factory and libpq arguments without any network connection."""
    import importlib.util
    from unittest.mock import patch
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.x509.oid import NameOID
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    from backend.app import main as original_main
    from loanhub import gateway, staff_bootstrap

    company = uuid4()
    key, ca_key = (rsa.generate_private_key(public_exponent=65537,key_size=2048) for _ in range(2))
    public = key.public_key()
    pem = public.public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo)
    pin = hashlib.sha256(public.public_bytes(
        serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,"synthetic staff DB CA")])
    now = datetime.now(timezone.utc)
    ca = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now-timedelta(days=1)).not_valid_after(now+timedelta(days=1))
          .add_extension(x509.BasicConstraints(ca=True,path_length=None),critical=True)
          .sign(ca_key,hashes.SHA256()).public_bytes(serialization.Encoding.PEM))
    password = secrets.token_urlsafe(48)
    plan = dict(version=1,mode=staff_bootstrap.MODE,company_id=str(company),
        public_origin=PUBLIC,loanhub_origin=API,loanhub_key_sha256=pin,
        expected_schema="synthetic_schema",expected_role="synthetic_login",
        staff_identity_reviewed=True,persistent_session_policy_reviewed=True,
        client_directory_reviewed=False,identity_review_reviewed=False,
        database_host="private-fixture.invalid",database_port=55432,database_name="synthetic_staff",
        database_ca_sha256=hashlib.sha256(ca).hexdigest())
    env = {"LOANHUB_BATLOKOA_COMPANY_ID":str(company)}
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        def write(name, raw):
            path = root/name
            path.write_bytes(raw)
            path.chmod(0o600)
        def manifest(value):
            write("registration.json",json.dumps(value).encode())
        manifest(plan)
        write("loanhub-public.pem",pem)
        write("session-keys.json",json.dumps(dict(active_key_id="review",keys={
            "review":base64.b64encode(secrets.token_bytes(32)).decode()})).encode())
        write("database-password",password.encode())
        write("database-ca.pem",ca)
        marker, calls = object(), []
        def no_network(**kwargs):
            # Actual libpq option parser, not a connection. The password and
            # certificate never leave the synthetic fixture or get logged.
            parsed = conninfo_to_dict(make_conninfo(**kwargs))
            assert parsed["host"] == plan["database_host"] and parsed["port"] == str(plan["database_port"])
            assert parsed["dbname"] == plan["database_name"] and parsed["user"] == plan["expected_role"]
            assert parsed["password"] == password
            assert parsed["sslmode"] == "verify-full" and parsed["gssencmode"] == "disable"
            assert parsed["sslcertmode"] == "disable"
            assert parsed["options"] == "-c statement_timeout=10000 -c lock_timeout=5000 -c search_path=pg_catalog,synthetic_schema"
            assert parsed["sslrootcert"].startswith("/proc/self/fd/")
            assert Path(parsed["sslrootcert"]).read_bytes() == ca
            assert_sealed_trust(parsed["sslrootcert"])
            assert "hostaddr" not in parsed and "service" not in parsed
            calls.append(True)
            return marker
        def fresh_app():
            spec = importlib.util.spec_from_file_location("backend.app._staff_mount_review",original_main.__file__)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            monkeypatch.setattr(original_main,"app",module.app)
            return module.app
        with patch.dict(os.environ,env,clear=True), monkeypatch.context() as m:
            m.setattr(staff_bootstrap,"MOUNT",root)
            m.setattr(psycopg,"connect",no_network)
            with patch.object(httpx,"Client",side_effect=AssertionError("unexpected HTTP client")):
                # A valid-looking private mount alone cannot activate the default.
                default = fresh_app()
                assert gateway.create_app() is default
                assert getattr(default.state,"staff_login_config",None) is None
                app = fresh_app()
                assert staff_bootstrap.create_app() is app
                assert not calls
                cfg = app.state.staff_login_config
                assert type(cfg.store) is PostgresStaffSessionStore and cfg.client is None
                assert app.state.lending_mode == "read"
                assert not getattr(app.state,"staff_attendance_enabled",False)
                assert not getattr(app.state,"staff_client_directory_enabled",False)
                assert not getattr(app.state,"staff_registration_identity_review_enabled",False)
            assert cfg.store._connect() is marker and len(calls) == 1
            with patch.dict(os.environ,{"PGHOSTADDR":"192.0.2.1"}):
                with pytest.raises(psycopg.OperationalError):
                    cfg.store._connect()
                with pytest.raises(ValueError):
                    staff_bootstrap._assemble(root,os.environ)
            write("database-ca.pem",ca+b"\n")
            with pytest.raises(psycopg.OperationalError):
                cfg.store._connect()
            write("database-ca.pem",ca)
            assert cfg.store._connect() is marker and len(calls) == 2
            for key_name,value in (
                ("company_id",str(uuid4())),("loanhub_key_sha256","0"*64),
                ("database_ca_sha256","0"*64),("expected_role","pg_read_all_data"),
                ("database_host","private-fixture.invalid,other.invalid"),
            ):
                manifest({**plan,key_name:value})
                with pytest.raises(ValueError):
                    staff_bootstrap._assemble(root,os.environ)
            manifest(plan)
            (root/"database-password").chmod(0o644)
            with pytest.raises(ValueError):
                staff_bootstrap._assemble(root,os.environ)
            (root/"database-password").chmod(0o600)
            write("loanhub-public.pem",pem+b"-----BEGIN PRIVATE KEY-----\ninvalid\n-----END PRIVATE KEY-----\n")
            with pytest.raises(ValueError):
                staff_bootstrap._assemble(root,os.environ)
            assert len(calls) == 2


@pytest.mark.asyncio
async def test_customer_mount_bootstrap_pins_both_storage_transports_without_activation(monkeypatch):
    """Actual staged public factory and real async pool lifecycle, synthetic mount only."""
    import importlib.util
    import ssl
    from unittest.mock import patch
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.x509.oid import NameOID
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    from backend.app import main as original_main
    from loanhub import customer_bootstrap as bootstrap, gateway
    from loanhub.linked_grant import approved_link_transport

    company=uuid4()
    signer, hub, ca_key=(rsa.generate_private_key(public_exponent=65537,key_size=2048) for _ in range(3))
    pem=hub.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo)
    pub_pin=hashlib.sha256(hub.public_key().public_bytes(
        serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
    row=json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signer.public_key()))
    row.update(kid="synthetic-review",alg="RS256",use="sig")
    jwks=json.dumps({"keys":[row]}).encode()
    issuer=bootstrap.ISSUER
    metadata=json.dumps(dict(issuer=issuer,authorization_endpoint=issuer+"/fixture/authorize",
        token_endpoint=issuer+"/fixture/token",jwks_uri=issuer+"/fixture/keys",
        id_token_signing_alg_values_supported=["RS256"],response_types_supported=["code"],
        grant_types_supported=["authorization_code"],code_challenge_methods_supported=["S256"],
        token_endpoint_auth_methods_supported=["none"])).encode()
    now=datetime.now(timezone.utc)
    name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,"synthetic customer DB CA")])
    cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name)
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now-timedelta(days=1)).not_valid_after(now+timedelta(days=1))
          .add_extension(x509.BasicConstraints(ca=True,path_length=None),critical=True)
          .sign(ca_key,hashes.SHA256()))
    ca=cert.public_bytes(serialization.Encoding.PEM)
    password,exchange=secrets.token_urlsafe(48),secrets.token_urlsafe(48)
    state=Fernet.generate_key()
    keys={"active_key_id":"review","keys":{"review":base64.b64encode(secrets.token_bytes(32)).decode()}}
    plan=dict(version=1,mode=bootstrap.MODE,company_id=str(company),
        public_origin=PUBLIC,loanhub_origin=API,issuer=issuer,client_id=bootstrap.AUDIENCE,
        registered_callback=CALLBACK,registered_by_operator=True,issuer_metadata_reviewed=True,
        proof_of_borrower_link_reviewed=True,persistent_session_policy_reviewed=True,
        existing_link_exchange_reviewed=True,issuer_metadata_sha256=hashlib.sha256(metadata).hexdigest(),
        approved_jwks_sha256=hashlib.sha256(jwks).hexdigest(),loanhub_key_sha256=pub_pin,
        expected_schema="synthetic_customer",expected_role="synthetic_login",
        database_host="private-fixture.invalid",database_port=55432,database_name="synthetic_registry",
        database_ca_sha256=hashlib.sha256(ca).hexdigest())
    env={"LOANHUB_BATLOKOA_COMPANY_ID":str(company)}
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory)
        def write(name, raw):
            path=root/name
            path.write_bytes(raw)
            path.chmod(0o600)
        def manifest(value):
            write("registration.json",json.dumps(value).encode())
        manifest(plan)
        write("issuer-metadata.json",metadata); write("approved-jwks.json",jwks)
        write("loanhub-public.pem",pem); write("oidc-state-key",state)
        write("grant-keys.json",json.dumps(keys).encode()); write("exchange-key",exchange.encode())
        write("database-password",password.encode()); write("database-ca.pem",ca)
        sync_calls,async_calls=[],[]
        def check_target(kwargs, dbname):
            assert kwargs["host"]==plan["database_host"] and int(kwargs["port"])==plan["database_port"]
            assert kwargs[dbname]==plan["database_name"] and kwargs["user"]==plan["expected_role"]
            assert kwargs["password"]==password
            assert "dsn" not in kwargs and "hostaddr" not in kwargs and "service" not in kwargs
        marker=object()
        def sync_boundary(**kwargs):
            parsed=conninfo_to_dict(make_conninfo(**kwargs)) # actual libpq parser
            check_target(parsed,"dbname")
            assert parsed["sslmode"]=="verify-full" and parsed["gssencmode"]=="disable"
            assert parsed["sslcertmode"]=="disable" and Path(parsed["sslrootcert"]).read_bytes()==ca
            assert_sealed_trust(parsed["sslrootcert"])
            assert parsed["options"]=="-c statement_timeout=10000 -c lock_timeout=5000 -c search_path=pg_catalog,synthetic_customer"
            sync_calls.append(True)
            return marker
        def review_tls(context):
            """Actual TLS handshake using memory BIOs; no socket or database."""
            leaf_key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
            host=plan["database_host"]
            subject=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,host)])
            def server_cert(issuer_name, issuer_key):
                return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer_name)
                    .public_key(leaf_key.public_key()).serial_number(x509.random_serial_number())
                    .not_valid_before(now-timedelta(hours=1)).not_valid_after(now+timedelta(hours=1))
                    .add_extension(x509.BasicConstraints(ca=False,path_length=None),critical=True)
                    .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]),critical=False)
                    .sign(issuer_key,hashes.SHA256()))
            def handshake(server, hostname):
                ci,co,si,so=(ssl.MemoryBIO() for _ in range(4))
                client=context.wrap_bio(ci,co,server_hostname=hostname)
                service=server.wrap_bio(si,so,server_side=True)
                completed=[False,False]
                for _ in range(20):
                    for index,peer,outgoing,incoming in ((0,client,co,si),(1,service,so,ci)):
                        if not completed[index]:
                            try:
                                peer.do_handshake()
                                completed[index]=True
                            except ssl.SSLWantReadError:
                                pass
                        payload=outgoing.read()
                        if payload:
                            incoming.write(payload)
                    if all(completed):
                        return client.getpeercert(binary_form=True)
                raise AssertionError("Synthetic TLS handshake did not complete")
            with tempfile.TemporaryDirectory() as temp:
                key_file,cert_file=Path(temp)/"key.pem",Path(temp)/"cert.pem"
                key_file.write_bytes(leaf_key.private_bytes(serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
                key_file.chmod(0o600)
                def server(cert):
                    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
                    cert_file.chmod(0o600)
                    service=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                    service.minimum_version=ssl.TLSVersion.TLSv1_2
                    service.load_cert_chain(cert_file,key_file)
                    return service
                approved=server_cert(name,ca_key)
                approved_server=server(approved)
                assert handshake(approved_server,host)==approved.public_bytes(serialization.Encoding.DER)
                with pytest.raises(ssl.SSLCertVerificationError):
                    handshake(approved_server,"different-fixture.invalid")
                with pytest.raises(ssl.SSLCertVerificationError):
                    handshake(server(server_cert(subject,leaf_key)),host)
        async def async_boundary(**kwargs):
            check_target(kwargs,"database")
            context=kwargs["ssl"]
            assert context.verify_mode==ssl.CERT_REQUIRED and context.check_hostname
            assert context.minimum_version>=ssl.TLSVersion.TLSv1_2
            assert context.get_ca_certs(binary_form=True)==[cert.public_bytes(serialization.Encoding.DER)]
            review_tls(context)
            assert kwargs["server_settings"]==dict(statement_timeout="10000",lock_timeout="5000",
                search_path="pg_catalog,synthetic_customer",application_name="batlokoa-independent-customer")
            async_calls.append(True)
            # No socket: the actual pool's connection boundary is deliberately
            # unavailable. Login must not start or release a session.
            raise ConnectionError("synthetic disconnected storage")
        def fresh_app():
            spec=importlib.util.spec_from_file_location("backend.app._customer_mount_review",original_main.__file__)
            module=importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            monkeypatch.setattr(original_main,"app",module.app)
            return module.app

        with patch.dict(os.environ,env,clear=True), monkeypatch.context() as m:
            m.setattr(bootstrap,"MOUNT",root)
            m.setattr(psycopg,"connect",sync_boundary)
            m.setattr(asyncpg,"connect",async_boundary)
            with patch.object(httpx,"Client",side_effect=AssertionError("unexpected upstream HTTP client")):
                default=fresh_app()
                assert gateway.create_app() is default
                assert getattr(default.state,"auth_route_config",None) is None
                assert getattr(default.state,"borrower_portal",None) is None
                app=fresh_app()
                assert bootstrap.create_app() is app
                auth=app.state.auth_route_config
                portal=app.state.borrower_portal
                linked=auth.login.linked_grants
                pool=auth.sessions._pool
                assert type(auth.sessions) is PostgresSessionStore
                assert type(auth.login.transactions) is PostgresOidcTransactionStore
                assert auth.login.transactions._pool is pool and linked.company==company
                assert auth.login.tenant_id==company and auth.login.provisioner is None
                assert linked._transport_factory is approved_link_transport
                assert auth.login.exchanger.transport is None and auth.login.exchanger.token_endpoint==issuer+"/fixture/token"
                assert portal.session_credential is linked.vault and portal.company==company
                assert portal.applications is False and portal.signing is False and portal.document_review is False
                assert not async_calls and not sync_calls
                with pytest.raises(RuntimeError):
                    async with pool.acquire():
                        pass
                async with app.router.lifespan_context(app):
                    # Actual asyncpg pool initializes at min_size=0 without
                    # connecting, then invokes our pinned connector on demand.
                    assert pool._pool is not None and not async_calls and not sync_calls
                    async with browser(app) as client:
                        denied=await client.get("/api/v1/auth/login")
                        assert denied.status_code==503 and "set-cookie" not in denied.headers
                        for path in ("/api/v1/auth/activate","/api/v1/loans/applications","/api/v1/payments/intents"):
                            assert (await client.post(path,json={})).status_code==503
                    assert len(async_calls)==1 and not sync_calls
                assert pool._pool is None
                assert linked.vault._connect() is marker and len(sync_calls)==1

                # Trust changes and environment overrides deny both drivers
                # before the patched connection boundary.
                write("database-ca.pem",ca+b"\n")
                with pytest.raises(psycopg.OperationalError):
                    linked.vault._connect()
                with pytest.raises(RuntimeError):
                    await pool._connect()
                write("database-ca.pem",ca)
                with patch.dict(os.environ,{"PGHOSTADDR":"192.0.2.1"}):
                    with pytest.raises(psycopg.OperationalError):
                        linked.vault._connect()
                    with pytest.raises(RuntimeError):
                        await pool._connect()
                    with pytest.raises(ValueError):
                        bootstrap._assemble(root,os.environ)
                with pytest.raises(RuntimeError):
                    await pool._connect("postgresql://unexpected.invalid/foreign")
                assert len(sync_calls)==1 and len(async_calls)==1
                for key,value in (("company_id",str(uuid4())),("issuer", "https://foreign.invalid"),
                                  ("client_id","loanhub"),("approved_jwks_sha256","0"*64),
                                  ("issuer_metadata_sha256","0"*64),("expected_role","pg_read_all_data"),
                                  ("persistent_session_policy_reviewed",False),("existing_link_exchange_reviewed",False)):
                    manifest({**plan,key:value})
                    with pytest.raises(ValueError):
                        bootstrap._assemble(root,env)
                manifest(plan)
                # Even if the manifest is updated to pin it, a private JWK,
                # unsafe endpoint, or reuse of the state encryption key fails.
                bad_jwks=json.dumps({"keys":[{**row,"d":"private-fixture"}]}).encode()
                write("approved-jwks.json",bad_jwks)
                manifest({**plan,"approved_jwks_sha256":hashlib.sha256(bad_jwks).hexdigest()})
                with pytest.raises(ValueError):
                    bootstrap._assemble(root,env)
                write("approved-jwks.json",jwks)
                bad_metadata=json.dumps({**json.loads(metadata),"token_endpoint":"https://foreign.invalid/token"}).encode()
                write("issuer-metadata.json",bad_metadata)
                manifest({**plan,"issuer_metadata_sha256":hashlib.sha256(bad_metadata).hexdigest()})
                with pytest.raises(ValueError):
                    bootstrap._assemble(root,env)
                write("issuer-metadata.json",metadata); manifest(plan)
                write("grant-keys.json",json.dumps({"active_key_id":"review","keys":{
                    "review":base64.b64encode(base64.urlsafe_b64decode(state)).decode()}}).encode())
                with pytest.raises(ValueError):
                    bootstrap._assemble(root,env)
                write("grant-keys.json",json.dumps(keys).encode())
                (root/"exchange-key").chmod(0o644)
                with pytest.raises(ValueError):
                    bootstrap._assemble(root,env)
                assert len(sync_calls)==1 and len(async_calls)==1
                # Both independently reviewed configurations can be attached
                # to one app, but must not share role/schema/key material.
                # The same mount remains inert for the ordinary factory.
                from loanhub import staff_bootstrap
                (root/"exchange-key").chmod(0o600)
                with tempfile.TemporaryDirectory() as staff_directory:
                    staff_root=Path(staff_directory)
                    m.setattr(staff_bootstrap,"MOUNT",staff_root)
                    staff_password=secrets.token_urlsafe(48)
                    staff_keys={"active_key_id":"staff-review","keys":{
                        "staff-review":base64.b64encode(secrets.token_bytes(32)).decode()}}
                    staff_plan=dict(version=1,mode=staff_bootstrap.MODE,company_id=str(company),
                        public_origin=PUBLIC,loanhub_origin=API,loanhub_key_sha256=pub_pin,
                        expected_schema="synthetic_staff",expected_role="synthetic_staff_login",
                        staff_identity_reviewed=True,persistent_session_policy_reviewed=True,
                        client_directory_reviewed=False,identity_review_reviewed=False,
                        database_host="staff-fixture.invalid",database_port=55433,database_name="synthetic_staff",
                        database_ca_sha256=hashlib.sha256(ca).hexdigest())
                    def staff_write(name, raw):
                        path=staff_root/name
                        path.write_bytes(raw); path.chmod(0o600)
                    def staff_manifest(value):
                        staff_write("registration.json",json.dumps(value).encode())
                    staff_manifest(staff_plan); staff_write("loanhub-public.pem",pem)
                    staff_write("session-keys.json",json.dumps(staff_keys).encode())
                    staff_write("database-password",staff_password.encode()); staff_write("database-ca.pem",ca)
                    default=fresh_app()
                    assert gateway.create_app() is default
                    assert getattr(default.state,"staff_login_config",None) is None
                    assert getattr(default.state,"auth_route_config",None) is None
                    combined=fresh_app()
                    assert bootstrap.create_combined_app() is combined
                    combined_auth=combined.state.auth_route_config
                    combined_staff=combined.state.staff_login_config
                    assert combined_auth.login.tenant_id==company and combined_staff.verifier._company_id==company
                    assert type(combined_staff.store) is PostgresStaffSessionStore
                    assert combined_staff.store is not combined_auth.sessions
                    assert combined.state.lending_mode=="read"
                    assert not getattr(combined.state,"staff_attendance_enabled",False)
                    assert not getattr(combined.state,"staff_account_creation_enabled",False)
                    assert not getattr(combined.state,"staff_client_directory_enabled",False)
                    assert not getattr(combined.state,"staff_registration_identity_review_enabled",False)
                    assert combined_auth.login.provisioner is None
                    assert auth_routes.SESSION_COOKIE!=staff_login_routes.COOKIE
                    async with combined.router.lifespan_context(combined):
                        # A cookie presented to the other portal is not a
                        # credential; neither store nor upstream is queried.
                        value=secrets.token_urlsafe(32)
                        async with browser(combined,cookies={staff_login_routes.COOKIE:value}) as client:
                            assert (await client.get(PORTAL)).status_code==401
                        async with browser(combined,cookies={auth_routes.SESSION_COOKIE:value}) as client:
                            assert (await client.get("/api/v1/staff/session")).status_code==401
                            for path in ("/api/v1/auth/activate","/api/v1/loans/applications","/api/v1/payments/intents"):
                                assert (await client.post(path,json={})).status_code==503
                    assert combined_auth.sessions._pool._pool is None
                    assert len(sync_calls)==1 and len(async_calls)==1

                    def rejected_combination():
                        untouched=fresh_app()
                        with pytest.raises(ValueError):
                            bootstrap.create_combined_app()
                        assert getattr(untouched.state,"batlokoa_binding",None) is None
                        assert getattr(untouched.state,"staff_login_config",None) is None
                        assert getattr(untouched.state,"auth_route_config",None) is None
                    for field,value in (("expected_role",plan["expected_role"]),
                                        ("expected_schema",plan["expected_schema"]),
                                        ("company_id",str(uuid4()))):
                        staff_manifest({**staff_plan,field:value})
                        rejected_combination()
                    staff_manifest(staff_plan)
                    staff_write("database-password",password.encode())
                    rejected_combination()
                    staff_write("database-password",staff_password.encode())
                    staff_write("session-keys.json",json.dumps(keys).encode())
                    rejected_combination()
                    staff_write("session-keys.json",json.dumps(staff_keys).encode())
                    other=signer.public_key()
                    other_pem=other.public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo)
                    other_pin=hashlib.sha256(other.public_bytes(
                        serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
                    staff_manifest({**staff_plan,"loanhub_key_sha256":other_pin})
                    staff_write("loanhub-public.pem",other_pem)
                    rejected_combination()
                    assert len(sync_calls)==1 and len(async_calls)==1


@pytest.mark.asyncio
async def test_existing_linked_grant_callback_restart_and_isolation(local_database, restricted_runtime):
    """Real persistent callback and vault with the actual opaque API contract."""
    from loanhub.linked_grant import ExistingLinkedGrantService, ISSUER as issuer, AUDIENCE, approved_link_transport
    from backend.app.approved_jwks import ApprovedJwksSnapshot
    from backend.app.oidc_discovery import parse_discovery
    from backend.app.staging_auth_assembly import PinnedSigningKeys
    from backend.app.staging_oidc import ApprovedStagingRegistration
    schema, make_pool, admin = local_database
    pool_a, pool_b = await restricted_runtime.make_pool(), await restricted_runtime.make_pool()
    from loanhub.persistence_preflight import (
        inspect_persistence_schema, inspect_runtime_permissions, inspect_storage_pair,
    )
    assert (await inspect_persistence_schema(pool_a, schema=schema)).ready
    for pool in (pool_a, pool_b):
        permissions = await inspect_runtime_permissions(pool, schema=schema,
                                                        expected_role=restricted_runtime.role)
        assert permissions.ready, permissions
        paired = await inspect_storage_pair(pool, restricted_runtime.connect, schema=schema,
            expected_async_role=restricted_runtime.role, expected_sync_role=restricted_runtime.role)
        assert paired.ready, paired
    company, borrower, subject, sid, user = (uuid4() for _ in range(5))
    foreign, foreign_subject = uuid4(), uuid4()
    links = PostgresCustomerLinkStore(await make_pool(), schema=schema)
    await links.bind_once(issuer=issuer, subject=str(subject), tenant_id=company, borrower_id=borrower,
                          proof_id="synthetic-proof", consent_reference="synthetic-consent")
    await links.bind_once(issuer=issuer, subject=str(foreign_subject), tenant_id=foreign, borrower_id=uuid4(),
                          proof_id="synthetic-foreign", consent_reference="synthetic-foreign")
    oidc, hub = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
    # Use the original offline operator-approved public-key snapshot even
    # in the actual synthetic callbacks. No dynamic JWKS source or network.
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(oidc.public_key()))
    jwk.update(kid="fixture-approved", alg="RS256", use="sig")
    keys = ApprovedJwksSnapshot({"keys": [jwk]})
    registration = ApprovedStagingRegistration(issuer, AUDIENCE, PUBLIC, CALLBACK,
        company, True, True, True)
    metadata = parse_discovery(dict(issuer=issuer, authorization_endpoint=issuer+"/authorize",
        token_endpoint=issuer+"/token", jwks_uri=issuer+"/fixture-keys",
        id_token_signing_alg_values_supported=["RS256"], response_types_supported=["code"],
        grant_types_supported=["authorization_code"], code_challenge_methods_supported=["S256"],
        token_endpoint_auth_methods_supported=["none"]), expected_issuer=issuer)
    signing = PinnedSigningKeys(metadata.jwks_uri, keys)
    approval = dict(registration=registration, issuer_metadata=metadata, signing_keys=signing)
    vault_keys, encryption, exchange_key = {"review": secrets.token_bytes(32)}, Fernet.generate_key(), secrets.token_urlsafe(48)
    remote_token, nonce, challenge = "", "", ""
    request_log, upstream_writes = [], []
    invalid_sid, bad_result, revoke_during_read, unknown_kid = False, False, False, False
    presented_subject = subject
    front_channel = None

    async def provider(request):
        nonlocal nonce, challenge, presented_subject
        assert str(request.url) == issuer + "/token"
        fields = parse_qs(request.content.decode())
        if front_channel is not None:
            nonce, challenge, choice = front_channel.consume_exchange(fields)
            presented_subject = foreign_subject if choice == "foreign" else subject
        assert base64.urlsafe_b64encode(hashlib.sha256(fields["code_verifier"][0].encode()).digest()
            ).rstrip(b"=").decode() == challenge
        now = int(time.time())
        claims = dict(iss=issuer, aud=AUDIENCE, sub=str(presented_subject), sid=str(sid), iat=now, nbf=now, exp=now+1200)
        signed_headers = {"kid": "unknown-fixture" if unknown_kid else "fixture-approved"}
        return httpx.Response(200, json=dict(token_type="Bearer",
            access_token=jwt.encode(dict(claims, token_use="access"), oidc, algorithm="RS256",
                                    headers=signed_headers),
            id_token=jwt.encode(dict(claims, sid=str(uuid4()) if invalid_sid else str(sid), nonce=nonce,
                token_use="id", phone_number_verified=True, phone_number="50000000"), oidc,
                algorithm="RS256", headers=signed_headers)))

    def upstream(request):
        nonlocal remote_token
        request_log.append((request.method, request.url.path))
        assert str(request.url).startswith(API + "/") and "cookie" not in request.headers
        if request.url.path == "/api/v1/borrower-portal/exchange":
            assert request.method == "POST" and "x-activation" not in request.headers
            assert request.headers["x-portal-key"] == exchange_key and not request.content
            identity = jwt.decode(request.headers["x-identity"], oidc.public_key(), algorithms=["RS256"],
                                  audience=AUDIENCE, issuer=issuer)
            assert identity["sid"] == str(sid) and identity["sub"] == str(subject)
            assert identity["phone_number_verified"] is True and identity["nonce"] == nonce
            remote_token = "bp1_" + secrets.token_urlsafe(32)
            upstream_writes.append(remote_token)
            return httpx.Response(200, json=dict(company_id=str(company), borrower_id=str(borrower),
                subject=str(subject), sid=str(uuid4()) if bad_result else str(sid),
                token=remote_token, expires_in=900))
        assert request.method == "GET" and "x-identity" not in request.headers and "x-portal-key" not in request.headers
        if not remote_token or request.headers.get("authorization") != "Bearer " + remote_token:
            return httpx.Response(403)
        if request.url.path == "/api/v1/borrower-portal/context":
            return httpx.Response(200, json=dict(company_id=str(company), borrower_id=str(borrower), user_id=str(user)))
        assert request.url.path == "/api/v1/borrower-portal"
        if revoke_during_read:
            remote_token = ""
        return httpx.Response(200, json=dict(company_id=str(company), borrower_id=str(borrower),
            product=None, applications=[], loans=[dict(reference="SYNTHETIC-PORTFOLIO-REVIEW", balance_minor=12001,
                status="active", schedule=[dict(number=1, due="2027-01-23", due_minor=12001,
                                                 paid_minor=0, status="pending")])]))

    def vault():
        return PersistentBorrowerVault(restricted_runtime.connect, company=company, issuer=issuer,
            keys=vault_keys, active_key_id="review", verify_token_for=lambda *args: None, schema=schema)

    def worker(pool):
        storage = vault()
        linked = ExistingLinkedGrantService(company=company, vault=storage, keys=keys,
            exchange_key=exchange_key, transport_factory=lambda: httpx.MockTransport(upstream))
        sessions = PostgresSessionStore(pool, schema=schema)
        login = OidcLoginService(issuer, issuer+"/authorize", issuer+"/token", AUDIENCE, CALLBACK,
            company, CentralAuthVerifier(issuer, AUDIENCE, keys),
            PostgresOidcTransactionStore(pool, encryption_key=encryption, schema=schema),
            BackchannelCodeExchanger(issuer+"/token", AUDIENCE, CALLBACK, httpx.MockTransport(provider)),
            OidcIdTokenVerifier(issuer, AUDIENCE, keys), sessions, linked_grants=linked)
        app = FastAPI()
        app.include_router(auth_routes.router)
        app.include_router(borrower_portal.router)
        from loanhub.gateway import check_public_binding
        auth = auth_routes.AuthRouteConfig(login, sessions, PUBLIC)
        # Admission is tested against an inert public-shaped configuration,
        # NOT the private MockTransport setup actually used for callbacks.
        # No network transport is opened or invoked by the guard.
        public_linked = ExistingLinkedGrantService(company=company, vault=storage, keys=keys,
            exchange_key=exchange_key, transport_factory=approved_link_transport)
        public_login = replace(login, exchanger=BackchannelCodeExchanger(metadata.token_endpoint,
            AUDIENCE, CALLBACK), linked_grants=public_linked)
        public_auth = replace(auth, login=public_login)
        def approve(candidate=public_auth, candidate_vault=storage, **overrides):
            return check_public_binding(company, candidate, hub.public_key(), candidate_vault, None,
                                        **{**approval, **overrides})
        approve()
        wrong_storage = PersistentBorrowerVault(restricted_runtime.connect, company=company,
            issuer=issuer, keys=vault_keys, active_key_id="review",
            verify_token_for=lambda *args: None, schema="another_fixture")
        wrong_linked = ExistingLinkedGrantService(company=company, vault=wrong_storage, keys=keys,
            exchange_key=exchange_key, transport_factory=approved_link_transport)
        for invalid in (
            (company, public_auth, hub.public_key(), storage, object()),
            (uuid4(), public_auth, hub.public_key(), storage, None),
            (company, public_auth, hub.public_key(), lambda *_: None, None),
            (company, public_auth, object(), storage, None),
            (company, replace(public_auth, sessions=object()), hub.public_key(), storage, None),
            (company, replace(public_auth, login=replace(public_login, linked_grants=None)), hub.public_key(), storage, None),
            (company, replace(public_auth, login=replace(public_login, linked_grants=wrong_linked)),
             hub.public_key(), wrong_storage, None),
            (company, replace(public_auth, login=replace(public_login, transactions=PostgresOidcTransactionStore(
                pool, encryption_key=encryption, schema="another_fixture"))), hub.public_key(), storage, None),
            (company, replace(public_auth, login=replace(public_login, transactions=PostgresOidcTransactionStore(
                object(), encryption_key=encryption, schema=schema))), hub.public_key(), storage, None),
        ):
            with pytest.raises(ValueError):
                check_public_binding(*invalid, **approval)
        for override in (
            dict(registration=None),
            dict(registration=replace(registration, registered_by_operator=False)),
            dict(registration=replace(registration, proof_of_borrower_link_reviewed=False)),
            dict(issuer_metadata=replace(metadata, token_endpoint=issuer+"/not-reviewed-token")),
            dict(issuer_metadata=replace(metadata, token_endpoint_auth_methods_supported=("client_secret_basic",))),
            dict(issuer_metadata=replace(metadata, token_endpoint_auth_methods_supported="none")),
            dict(signing_keys=replace(signing, jwks_uri=issuer+"/wrong-keys")),
            dict(signing_keys=replace(signing, source=SimpleNamespace(get_signing_key_from_jwt=lambda _: None))),
        ):
            with pytest.raises(ValueError):
                approve(**override)
        # The declared service endpoint may be correct while the injected
        # exchanger alone points elsewhere. These must fail before any I/O.
        for exchanger in (
            BackchannelCodeExchanger("https://foreign.example.invalid/token", AUDIENCE, CALLBACK),
            BackchannelCodeExchanger(issuer+"/other-token", AUDIENCE, CALLBACK),
            BackchannelCodeExchanger(metadata.token_endpoint, "other-fixture", CALLBACK),
            BackchannelCodeExchanger(metadata.token_endpoint, AUDIENCE, PUBLIC+"/other-callback"),
            login.exchanger,  # mock transport
        ):
            with pytest.raises(ValueError):
                approve(replace(public_auth, login=replace(public_login, exchanger=exchanger)))
        with pytest.raises(ValueError):
            approve(replace(public_auth, login=replace(public_login, linked_grants=linked)))
        with pytest.raises(ValueError):
            approve(replace(public_auth, login=replace(public_login,
                authorization_endpoint=issuer+"/other-authorize")))
        with pytest.raises(ValueError):
            approve(replace(public_auth, login=replace(public_login, id_token_verifier=
                OidcIdTokenVerifier(issuer, "other-fixture", keys))))
        _bind(app, company, auth=auth, public_key=hub.public_key(), session_token_for=storage)
        app.state.borrower_portal = replace(app.state.borrower_portal, transport=httpx.MockTransport(upstream))
        return app

    async def callback(app, *, expected=303):
        nonlocal nonce, challenge
        async with browser(app) as client:
            start = await client.get("/api/v1/auth/login")
            assert start.status_code == 303
            params = httpx.URL(start.headers["location"]).params
            challenge, nonce = params["code_challenge"], params["nonce"]
            state = dict(client.cookies)
            response = await client.get(CALLBACK, params={"state":params["state"], "code":"synthetic-linked"})
            assert response.status_code == expected, response.text
            if expected == 303:
                assert response.headers["location"] == PUBLIC + "/borrower/"
                assert remote_token and remote_token not in str(response.headers) and remote_token not in response.text
            else:
                assert auth_routes.SESSION_COOKIE not in client.cookies
            saved = dict(client.cookies)
        async with browser(app, cookies=state) as replay:
            assert (await replay.get(CALLBACK, params={"state":params["state"], "code":"replay"})).status_code == 401
        return saved

    app = worker(pool_a)
    async with browser(app) as client:
        assert (await client.post("/api/v1/auth/activate", json={"code":"0"*32, "consent":True})).status_code == 503
    # Unknown signing kid, wrong ID/access SID and foreign/unlinked identity
    # fail before any LoanHub exchange.
    unknown_kid = True
    await callback(app, expected=401)
    unknown_kid = False
    invalid_sid = True
    await callback(app, expected=401)
    invalid_sid, presented_subject = False, foreign_subject
    await callback(app, expected=401)
    presented_subject = uuid4()
    await callback(app, expected=401)
    assert not upstream_writes and not request_log
    presented_subject = subject
    first = await callback(app)
    assert len(upstream_writes) == 1
    # Repeating a valid callback on the same central session uses the active
    # stored grant instead of revoking the prior remote grant.
    same = await callback(app)
    assert len(upstream_writes) == 1
    session = await PostgresSessionStore(pool_b, schema=schema).resolve(first[auth_routes.SESSION_COOKIE])
    assert vault()(session).token == remote_token
    row = await admin.fetchrow(f'SELECT encrypted_payload FROM "{schema}".customer_grants WHERE central_sid=$1', sid)
    assert bytes(row["encrypted_payload"]).startswith(b"BFS2:") and remote_token.encode() not in row["encrypted_payload"]
    await pool_a.close()
    app = worker(pool_b)
    async with browser(app, cookies=first) as client:
        result = await client.get(PORTAL)
        assert result.status_code == 200 and result.json()["loans"][0]["balance_minor"] == 12001
        # Actual LoanHub opaque grants may last 900 seconds while the
        # compiled UI rejects a display lease longer than 300 seconds.
        assert 0 < result.json()["expires_in"] <= 300
        assert vault()(session).expires_at > datetime.now(timezone.utc)+timedelta(seconds=300)
        assert remote_token not in result.text
        revoke_during_read = True
        assert (await client.get(PORTAL)).status_code == 403
        revoke_during_read = False
    async with browser(app, cookies=same) as client:
        assert (await client.get(PORTAL)).status_code == 403
    await callback(app, expected=401)  # remotely revoked, no duplicate issuance
    assert len(upstream_writes) == 1
    # An expired and authenticated V2 envelope can renew on fresh signed
    # OIDC proof; do not revive a revoked row or merely widened expiry.
    original = await admin.fetchrow(f'SELECT link_id,encrypted_payload,expires_at FROM "{schema}".customer_grants WHERE central_sid=$1', sid)
    expiry = datetime.now(timezone.utc) - timedelta(seconds=2)
    expired = vault()._encode(vault()._scope(session), original["link_id"], expiry,
                               upstream_writes[0], linked=True)
    await admin.execute(f'UPDATE "{schema}".customer_grants SET encrypted_payload=$1,expires_at=$2 WHERE central_sid=$3',
                         expired, expiry, sid)
    assert vault()(session) is None
    renewed = await callback(app)
    assert len(upstream_writes) == 2
    active = await PostgresSessionStore(pool_b, schema=schema).resolve(renewed[auth_routes.SESSION_COOKIE])
    assert vault()(active).token == remote_token and vault().revoke(active)
    # Revocation cannot be cleared or the encrypted credential replaced by
    # this restricted runtime login, even with its permitted UPDATE columns.
    # The row remains readable, so the actual callback refuses before exchange.
    async with pool_b.acquire() as conn:
        assert await conn.fetchval(f'SELECT revoked_at FROM "{schema}".customer_grants WHERE central_sid=$1', sid)
        for update in ("revoked_at=NULL", "expires_at=clock_timestamp()", "encrypted_payload=decode('00','hex')"):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute(f'UPDATE "{schema}".customer_grants SET {update} WHERE central_sid=$1', sid)
    assert vault()(active) is None
    await callback(app, expected=401)
    assert len(upstream_writes) == 2

    # Fresh SID with a mismatched exchange response never gets a session cookie
    # or a stored grant. The remote auth grant itself is synthetic and may have
    # been issued, which is why the adapter does not retry the exchange.
    sid = uuid4()
    bad_result = True
    await callback(app, expected=401)
    assert await admin.fetchval(f'SELECT count(*) FROM "{schema}".customer_grants WHERE central_sid=$1', sid) == 0
    bad_result, sid = False, uuid4()
    latest = await callback(app)
    active = await PostgresSessionStore(pool_b, schema=schema).resolve(latest[auth_routes.SESSION_COOKIE])
    assert active and vault()(active).token == remote_token
    async with browser(app, cookies=latest) as client:
        result = await client.get(PORTAL)
        assert result.status_code == 200
        assert (await client.post("/api/v1/auth/logout", headers={"x-csrf-token":result.json()["csrf"]})).status_code in (200,204)
    async with browser(app, cookies=latest) as replay:
        assert (await replay.get(PORTAL)).status_code == 401
    # The persistent session revoked by the actual logout is immutable as well.
    async with pool_b.acquire() as conn:
        assert await conn.fetchval(f'SELECT revoked_at FROM "{schema}".customer_sessions WHERE central_sid=$1', sid)
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute(f'UPDATE "{schema}".customer_sessions SET revoked_at=NULL WHERE central_sid=$1', sid)
    assert await PostgresSessionStore(pool_b, schema=schema).resolve(latest[auth_routes.SESSION_COOKIE]) is None
    assert await admin.fetchval(f'SELECT count(*) FROM "{schema}".customer_account_links') == 2

    if os.environ.get("REVIEW_BROWSER_BUILD"):
        # Exercise the actual compiled UI against a fresh OIDC callback-issued
        # *opaque* grant; do not manually inject a local JWT proof.
        sid = uuid4()
        candidate = await callback(worker(pool_b))
        credential = candidate[auth_routes.SESSION_COOKIE]
        proof = candidate["__Host-batlokoa_csrf"]
        sessions = PostgresSessionStore(pool_b, schema=schema)
        active = await sessions.resolve(credential)
        assert active is not None and vault()(active).token.startswith("bp1_")
        stamp = int(time.time())
        foreign_grant = await sessions.issue(tenant_id=foreign, claims=CentralAccessClaims(
            iss=issuer, aud=AUDIENCE, sub=str(foreign_subject), sid=str(uuid4()),
            iat=stamp, exp=stamp+600, token_use="access"))
        await review_compiled_browser(worker(await restricted_runtime.make_pool()), credential=credential, proof=proof,
            foreign=foreign_grant.session_token, foreign_proof=foreign_grant.csrf_token)
        assert await sessions.resolve(credential) is None and vault()(active) is None
        assert await sessions.resolve(foreign_grant.session_token) is not None
        print("Persistent compiled browser: existing-linked opaque callback grant, capped display lease, tenant denial and durable logout/replay passed")

        # Drive a second fresh browser through the actual Sign in button,
        # cross-origin authorization screen and top-level callback. No local
        # session or state cookie is seeded by the test for this path.
        from oidc_frontchannel_review import FrontChannelReview, ISSUER as FIXTURE_ISSUER, CLIENT as FIXTURE_CLIENT
        assert issuer == FIXTURE_ISSUER and AUDIENCE == FIXTURE_CLIENT
        front_channel = FrontChannelReview()
        sid = uuid4()
        exchanges_before = len(upstream_writes)
        await review_compiled_browser(worker(await restricted_runtime.make_pool()), oidc_fixture=front_channel)
        assert front_channel.choices == front_channel.exchanges == ["foreign", "linked"]
        assert not front_channel.pending and not front_channel.codes
        assert len(upstream_writes) == exchanges_before + 1
        rows = await admin.fetch(f'''SELECT s.revoked_at, l.tenant_id, l.borrower_id
            FROM "{schema}".customer_sessions s
            JOIN "{schema}".customer_account_links l ON l.id=s.link_id
            WHERE s.central_sid=$1''', sid)
        assert len(rows) == 1 and rows[0]["revoked_at"] is not None
        assert (rows[0]["tenant_id"], rows[0]["borrower_id"]) == (company, borrower)
        assert await admin.fetchval(f'SELECT count(*) FROM "{schema}".customer_account_links') == 2
        assert await admin.fetchval(f'SELECT count(*) FROM "{schema}".oidc_login_transactions') == 0
        row = await admin.fetchrow(f'SELECT encrypted_payload FROM "{schema}".customer_grants WHERE central_sid=$1', sid)
        assert row and bytes(row["encrypted_payload"]).startswith(b"BFS2:") and remote_token.encode() not in row["encrypted_payload"]
        assert await sessions.resolve(foreign_grant.session_token) is not None
        print("Compiled borrower sign-in: cross-origin synthetic account choice, foreign denial, linked callback, persistent encrypted grant, fresh navigation and logout passed")


@pytest.mark.asyncio
async def test_linked_grant_concurrent_callbacks_share_authenticated_slot(local_database):
    """Concurrent callbacks cannot issue overlapping grants for one SID."""
    from backend.app.borrower_portal import SessionCredential
    from loanhub.linked_grant import ISSUER as issuer, AUDIENCE
    schema, make_pool, admin = local_database
    pool = await make_pool()
    company, borrower, subject, sid = (uuid4() for _ in range(4))
    await PostgresCustomerLinkStore(pool, schema=schema).bind_once(issuer=issuer, subject=str(subject),
        tenant_id=company, borrower_id=borrower, proof_id="synthetic-proof", consent_reference="synthetic-consent")
    sessions = PostgresSessionStore(pool, schema=schema)
    now = int(time.time())
    session_grant = await sessions.issue(tenant_id=company, claims=CentralAccessClaims(
        iss=issuer, aud=AUDIENCE, sub=str(subject), sid=str(sid), iat=now, exp=now+300, token_use="access"))
    session = await sessions.resolve(session_grant.session_token)
    keys = {"review": secrets.token_bytes(32)}
    token = "bp1_" + secrets.token_urlsafe(32)
    issued = []

    def vault():
        return PersistentBorrowerVault(lambda: psycopg.connect(URL), company=company, issuer=issuer,
            keys=keys, active_key_id="review", verify_token_for=lambda *args: None, schema=schema)

    def issue():
        issued.append(True)
        time.sleep(0.08)  # A slow synthetic grant exchange.
        return SessionCredential(token, datetime.now(timezone.utc) + timedelta(seconds=120))

    def verify(active, candidate):
        return token if active == session and candidate == token else None

    def provision():
        return vault().provision_linked(session, issue=issue, verify=verify)

    assert await asyncio.gather(asyncio.to_thread(provision), asyncio.to_thread(provision)) == [True, True]
    assert len(issued) == 1 and vault()(session).token == token
    assert await admin.fetchval(f'SELECT count(*) FROM "{schema}".customer_grants') == 1
    assert not vault().provision_linked(replace(session, central_sid=uuid4()), issue=issue, verify=verify)
    assert await sessions.revoke_central_session(sid) == 1
    assert vault()(session) is None and not provision() and len(issued) == 1


@pytest.mark.asyncio
async def test_synthetic_payroll_browser_transport_and_staff_session_isolation():
    """Actual staged gateway, compiled synthetic-only adapter, durable staff login.
    The provider, documents, loan commitments and policy result are synthetic.
    The exact LoanHub handler is separately checked by payroll_contract_review.
    """
    from loanhub.budget import PATH as BUDGET, install as install_budget
    from loanhub.payroll_review import CAPABILITY, PATH as PAYROLL, PayrollReviewService, install as install_payroll

    schema = "integrated_payroll_" + uuid4().hex
    with restricted_staff_runtime(schema) as runtime:
        connect = runtime.connect
        keys = {"review":secrets.token_bytes(32)}
        store = PostgresStaffSessionStore(connect, keys=keys, active_key_id="review")
        company, other_company, user, other_user = uuid4(), uuid4(), uuid4(), uuid4()
        branch = UUID("00000000-0000-4000-8000-000000000001")
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        def token(subject):
            return jwt.encode(dict(user_id=str(subject), token_type="access", session_jti="review",
                                   exp=int(time.time())+600),key,algorithm="RS256")
        access, other_access = token(user), token(other_user)
        session, csrf = store.issue(access, 600)
        foreign, foreign_csrf = store.issue(other_access, 600)
        def auth(request):
            assert request.method == "GET" and str(request.url) == API + "/api/v1/auth/me"
            presented = request.headers["authorization"]
            if presented == "Bearer " + access:
                subject, tenant = user, company
            else:
                assert presented == "Bearer " + other_access
                subject, tenant = other_user, other_company
            return httpx.Response(200, json=dict(id=str(subject),role="loan_officer",is_active=True,
                is_verified=True,must_change_password=False,memberships=[dict(company_id=str(tenant),
                branch_id=str(branch),role="loan_officer",is_active=True)]))
        calls = []
        def checked(request):
            assert request.method == "POST"
            assert request.headers["authorization"] == "Bearer " + access
            assert request.headers["x-company-id"] == str(company)
            assert request.headers["x-active-role"] == "loan_officer" and "cookie" not in request.headers
            calls.append(request.url.path)
        def payroll(request):
            checked(request)
            assert str(request.url) == API + "/api/v1/company-clients/registration-payroll-check"
            for expected in ("Sýnthetic Middle".encode(), b"Borrower", b"1992-02-29", b"111111111111",
                             b"%PDF-1.4\nSYNTHETIC BROWSER ID", b"%PDF-1.4\nSYNTHETIC BROWSER PAY"):
                assert expected in request.content
            assert request.content.count(b'filename="document.pdf"') == 2
            # A simulated employee mismatch cannot produce a payroll proof.
            if b'0000422' in request.content:
                assert b'0000421' not in request.content
                return httpx.Response(409, json={"code":"MISMATCH"})
            assert b'0000421' in request.content
            expiry = int(time.time())+600
            receipt=f"{expiry}."+"b"*64
            return httpx.Response(200,json=dict(ok=True,proof=receipt,expires_at=expiry,
                income=dict(gross="4500.01",net="2999.90",deductions="1500.11",
                            receipt=receipt,signature="a"*64)))
        def budget(request):
            checked(request)
            assert str(request.url) == API + "/api/v1/company-clients/registration-budget"
            data=json.loads(request.content)
            assert "review_scope" not in data and "branch_id" not in data and "net" not in data
            assert data["payroll"]["net"] == "2999.90"
            assert {name:data[name] for name in ("tracked","loanhub","debt","payroll_debt","living","dependants")} == {
                "tracked":"600.00","loanhub":"300.00","debt":"100.00",
                "payroll_debt":"400.00","living":"500.00","dependants":2}
            return httpx.Response(200,json=dict(source="matched_payslip",disposable="1599.90",
                estimate="499.95",monthly_commitments="1000.00",outside_payroll="600.00",
                allowances="300.00",minimum_remaining="900.00",remaining="1099.95",
                limiting_factors=["debt_ratio"],payroll_debt="400.00"))
        with httpx.Client(transport=httpx.MockTransport(auth),trust_env=False) as client:
            verifier = LoanHubStaffVerifier(origin=API, public_key=key.public_key(),batlokoa_company_id=company,
                                            client=client,company_lending=True)
            app = FastAPI()
            cfg = staff_login_routes.StaffLoginConfig(PUBLIC,API,verifier,store,client)
            app.state.staff_login_config = cfg
            app.state.lending_mode = "read"
            review = PayrollReviewService(company=company,key=secrets.token_bytes(32),
                                          transport=httpx.MockTransport(payroll))
            install_budget(app,cfg,company,transport=httpx.MockTransport(budget),review=review)
            install_payroll(app,cfg,company,review)
            if os.environ.get("REVIEW_BROWSER_BUILD"):
                await review_compiled_browser(app,credential=session,proof=csrf,foreign=foreign,
                                             foreign_proof=foreign_csrf,payroll=True)
            else:
                app.include_router(staff_login_routes.router)
                def cookies(s,c):
                    return {staff_login_routes.COOKIE:s,staff_login_routes.CSRF_COOKIE:c}
                async with browser(app,cookies=cookies(foreign,foreign_csrf)) as remote:
                    response=await remote.post(CAPABILITY,json={"branch_id":str(branch)},
                                               headers={"x-csrf-token":foreign_csrf})
                    assert response.status_code==403 and not calls
                async with browser(app,cookies=cookies(session,csrf)) as remote:
                    headers={"x-csrf-token":csrf}
                    assert (await remote.post(CAPABILITY,json={"branch_id":str(branch)},headers=headers)).status_code==200
                    fields=dict(branch_id=str(branch),given_names="Sýnthetic Middle",surname="Borrower",
                                date_of_birth="1992-02-29",national_id="111111111111",employee_no="0000421")
                    files={"identity":("document.pdf",b"%PDF-1.4\nSYNTHETIC BROWSER ID\n%%EOF","application/pdf"),
                           "payslip":("document.pdf",b"%PDF-1.4\nSYNTHETIC BROWSER PAY\n%%EOF","application/pdf")}
                    mismatch=await remote.post(PAYROLL,data={**fields,"employee_no":"0000422"},
                        files=files,headers=headers)
                    assert mismatch.status_code==409 and "income" not in mismatch.json()
                    result=await remote.post(PAYROLL,data=fields,files=files,headers=headers)
                    assert result.status_code==200
                    data=result.json()
                    estimate=await remote.post(BUDGET,json=dict(branch_id=str(branch),payroll=data["income"],
                        review_scope=data["review_scope"],tracked="600.00",loanhub="300.00",debt="100.00",
                        payroll_debt="400.00",living="500.00",dependants=2),headers=headers)
                    assert estimate.status_code==200 and estimate.json()["estimate"]=="499.95"
                    assert (await remote.post("/api/v1/staff/logout",headers=headers)).status_code==200
                async with browser(app,cookies=cookies(session,csrf)) as replay:
                    assert (await replay.post(CAPABILITY,json={"branch_id":str(branch)},headers=headers)).status_code==403
            assert calls==["/api/v1/company-clients/registration-payroll-check",
                           "/api/v1/company-clients/registration-payroll-check",
                           "/api/v1/company-clients/registration-budget"]
            assert store.resolve(session) is None and store.resolve(foreign) is not None


@pytest.mark.asyncio
async def test_compiled_staff_directory_and_existing_identity_workflow():
    """Normal compiled staff shell and actual read-only routes, disposable database.

    A synthetic wrong-company directory response must never populate the view;
    a successful retry and the existing-identity advisory remain read-only.
    No external service, production registration or real borrower is involved.
    """
    from unittest.mock import patch
    from backend.app import (staff_clients_routes, staff_national_id_check_routes,
                             staff_registration_branches_routes, staff_registration_employer_routes)
    from backend.app.loanhub_staff_clients import LoanHubStaffClientDirectory
    from backend.app.loanhub_registration_review import LoanHubRegistrationReview

    schema = "integrated_staff_browser_" + uuid4().hex
    with restricted_staff_runtime(schema) as runtime:
        store = PostgresStaffSessionStore(runtime.connect,
            keys={"review": secrets.token_bytes(32)}, active_key_id="review")
        company, other_company, user, other_user, branch, other_branch, account, employer = (
            uuid4() for _ in range(8))
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        def token(subject):
            return jwt.encode(dict(user_id=str(subject), token_type="access", session_jti="review",
                                   exp=int(time.time())+600), key, algorithm="RS256")
        access, other_access = token(user), token(other_user)
        session, csrf = store.issue(access, 600)
        foreign, foreign_csrf = store.issue(other_access, 600)
        row = dict(id=str(account), account_reference="SYNTHETIC-STAFF-DIRECTORY",
                   full_name="Synthetic Staff Review Client", company_id=str(company),
                   branch_id=str(branch), status="active")
        searches, reads, login_attempts, issued = [], [], [], []
        issue = store.issue
        def observe_issue(token, ttl):
            assert token == access and 0 < ttl <= 600
            pair = issue(token, ttl)
            assert store.resolve(pair[0]) is not None
            issued.append(pair[0])
            return pair

        def respond(request):
            assert request.url.scheme == "https" and request.url.host == "api.loanhub.co.ls"
            assert "cookie" not in request.headers
            path = request.url.path
            if path == "/api/v1/auth/login":
                assert request.method == "POST" and "authorization" not in request.headers
                payload = json.loads(request.content)
                assert payload == {"phone": "00000000", "password": "synthetic-review-password",
                                   "otp": payload.get("otp")}
                login_attempts.append(payload["otp"])
                if login_attempts == ["000001"]:
                    return httpx.Response(401, json={"code": "SYNTHETIC_DENIED"})
                assert login_attempts == ["000001", "000002"]
                return httpx.Response(200, json={"token_type": "bearer", "access_token": access})
            if path == "/api/v1/auth/me":
                assert request.method == "GET"
                if request.headers["authorization"] == "Bearer " + access:
                    subject, tenant = user, company
                else:
                    assert request.headers["authorization"] == "Bearer " + other_access
                    subject, tenant = other_user, other_company
                return httpx.Response(200, json=dict(id=str(subject), role="loan_officer",
                    is_active=True, is_verified=True, must_change_password=False,
                    memberships=[dict(company_id=str(tenant), branch_id=str(branch),
                                      role="loan_officer", is_active=True)]))
            # These are the only allowed provider calls. Neither a financial
            # action, registration write nor an outbound network request exists.
            assert request.headers["authorization"] == "Bearer " + access
            assert request.headers["x-company-id"] == str(company)
            assert request.headers["x-active-role"] == "loan_officer"
            reads.append(path)
            if path == "/api/v1/company-clients/registration-review":
                assert request.method == "POST" and not request.url.query
                assert json.loads(request.content) == {"national_id": "TEST-NID", "branch_id": str(branch)}
                return httpx.Response(200, json=dict(decision="manual_review_required",
                    identity_match_found=True, legacy_capture_found=False,
                    requires_human_review=True, can_commit=False))
            assert request.method == "GET" and "TEST-NID" not in str(request.url)
            if path == "/api/v1/company-clients":
                assert request.url.params["branch_id"] == str(branch)
                assert request.url.params["limit"] == "30"
                searches.append(request.url.params["search"])
                if searches == ["", "fixture-failure"]:
                    return httpx.Response(200, json=[{**row, "company_id": str(other_company),
                        "account_reference": "FOREIGN-SYNTHETIC-DO-NOT-DISPLAY",
                        "full_name": "FOREIGN-SYNTHETIC-DO-NOT-DISPLAY"}])
                return httpx.Response(200, json=[row])
            if path == "/api/v1/branches/":
                assert request.url.params["limit"] == "100"
                return httpx.Response(200, json=[
                    dict(id=str(branch), company_id=str(company), name="Fixture Branch", is_active=True),
                    dict(id=str(other_branch), company_id=str(company), name="Other Branch", is_active=True)])
            assert path == "/api/v1/employer-groups" and request.url.params["limit"] == "500"
            return httpx.Response(200, json=[dict(id=str(employer), code="FIXTURE",
                name="Fixture Employer", is_active=True)])

        real_client = httpx.Client
        transport = httpx.MockTransport(respond)
        def metadata_client(**options):
            return real_client(transport=transport, **options)
        # Both metadata routes otherwise construct their own HTTP client.
        # Replace only their local transport, not authorization or route logic.
        mocked_httpx = SimpleNamespace(Client=metadata_client, HTTPError=httpx.HTTPError)
        with real_client(transport=transport, trust_env=False) as client, \
             patch.object(staff_registration_branches_routes, "httpx", mocked_httpx), \
             patch.object(staff_registration_employer_routes, "httpx", mocked_httpx), \
             patch.object(store, "issue", side_effect=observe_issue):
            verifier = LoanHubStaffVerifier(origin=API, public_key=key.public_key(),
                batlokoa_company_id=company, client=client, company_lending=True)
            app = FastAPI()
            app.state.staff_login_config = staff_login_routes.StaffLoginConfig(PUBLIC, API, verifier, store, client)
            app.state.lending_mode = "read"
            app.state.staff_client_directory_enabled = True
            app.state.staff_client_directory = LoanHubStaffClientDirectory(origin=API, client=client)
            app.state.staff_registration_identity_review_enabled = True
            app.state.staff_registration_identity_review = LoanHubRegistrationReview(origin=API, client=client)
            for module in (staff_clients_routes, staff_national_id_check_routes,
                           staff_registration_branches_routes, staff_registration_employer_routes):
                app.include_router(module.router)
            if os.environ.get("REVIEW_BROWSER_BUILD"):
                await review_compiled_browser(app, credential=session, proof=csrf, foreign=foreign,
                    foreign_proof=foreign_csrf, staff=True)
            else:
                app.include_router(staff_login_routes.router)
                def cookies(credential, proof):
                    return {staff_login_routes.COOKIE:credential, staff_login_routes.CSRF_COOKIE:proof}
                base = "/api/v1/staff/clients"
                async with browser(app, cookies=cookies(foreign, foreign_csrf)) as remote:
                    denied = await remote.get("/api/v1/staff/session")
                    assert denied.status_code == 401 and not reads
                async with browser(app, cookies=cookies(session, csrf)) as remote:
                    current = await remote.get("/api/v1/staff/session")
                    assert current.status_code == 200 and current.json()["branch_ids"] == [str(branch)]
                    normal = await remote.get(base)
                    assert normal.status_code == 200 and b"SYNTHETIC-STAFF-DIRECTORY" in normal.content
                    failed = await remote.get(base, params={"search": "fixture-failure"})
                    assert failed.status_code == 503 and b"FOREIGN-SYNTHETIC" not in failed.content
                    retry = await remote.get(base, params={"search": "fixture-failure"})
                    assert retry.status_code == 200 and retry.json() == normal.json()
                    branches = await remote.get(base+"/registration-branches")
                    assert branches.status_code == 200 and b"Fixture Branch" in branches.content
                    assert b"Other Branch" not in branches.content
                    employers = await remote.get(base+"/registration-employers")
                    assert employers.status_code == 200 and b"Fixture Employer" in employers.content
                    headers = {"x-csrf-token": csrf}
                    result = await remote.post(base+"/national-id-check", headers=headers,
                        json={"national_id": "TEST-NID", "branch_id": str(branch)})
                    assert result.status_code == 200 and result.json() == {
                        "status": "existing_or_review", "may_continue_preparation": False,
                        "registration_authorized": False, "human_review_required": True}
                    assert b"TEST-NID" not in result.content
                    assert (await remote.get(base)).json() == normal.json()
                    assert (await remote.post("/api/v1/staff/logout", headers=headers)).status_code == 200
                async with browser(app, cookies=cookies(session, csrf)) as remote:
                    assert (await remote.get(base)).status_code == 401
                async with browser(app) as remote:
                    payload = {"phone": "00000000", "password": "synthetic-review-password",
                               "otp": "000001"}
                    denied = await remote.post("/api/v1/staff/login", json=payload)
                    assert denied.status_code == 401 and not issued and "set-cookie" not in denied.headers
                    payload["otp"] = "000002"
                    accepted = await remote.post("/api/v1/staff/login", json=payload)
                    assert accepted.status_code == 200 and access not in accepted.text
                    session_cookie = next(c for c in accepted.headers.get_list("set-cookie")
                                          if c.startswith(staff_login_routes.COOKIE+"="))
                    assert all(flag in session_cookie for flag in ("HttpOnly", "Secure", "SameSite=strict"))
                    saved = dict(remote.cookies)
                    logged_in = await remote.get("/api/v1/staff/session")
                    assert logged_in.status_code == 200 and 0 < logged_in.json()["expires_in"] <= 600
                    assert (await remote.post("/api/v1/staff/logout",
                        headers={"x-csrf-token": saved[staff_login_routes.CSRF_COOKIE]})).status_code == 200
                async with browser(app, cookies=saved) as remote:
                    assert (await remote.get("/api/v1/staff/session")).status_code == 401
            assert searches == ["", "fixture-failure", "fixture-failure", ""]
            assert reads.count("/api/v1/company-clients/registration-review") == 1
            assert reads.count("/api/v1/branches/") == 1
            assert reads.count("/api/v1/employer-groups") == 1
            assert store.resolve(session) is None and store.resolve(foreign) is None
            assert login_attempts == ["000001", "000002"]
            assert len(issued)==1 and store.resolve(issued[0]) is None


@pytest.mark.asyncio
async def test_compiled_staff_lending_workspace_read_only_and_isolation():
    """Actual compiled staff host, staged lending router, restricted persistent store.

    The only provider is an explicit GET-only synthetic LoanHub transport.
    The ordinary non-browser job rehearses the precise same scope and durable
    revocation boundary; the SDK job also exercises the real Flutter/iframe.
    """
    from backend.app import company_lending
    from loanhub.staff_lending_fixture import (
        LendingWorkflowFixture, DESK, FIRST_REF, SECOND_REF, LOAN_REF,
        DOCUMENT_REF, FOREIGN_MARKER, PRIVATE_MARKER)

    compiled = bool(os.environ.get("REVIEW_BROWSER_BUILD"))
    f = LendingWorkflowFixture(delayed=compiled)
    schema = "integrated_lending_browser_" + uuid4().hex
    with restricted_staff_runtime(schema) as runtime:
        store_keys = {"review": secrets.token_bytes(32)}
        store = PostgresStaffSessionStore(runtime.connect, keys=store_keys, active_key_id="review")
        session, csrf = store.issue(f.token, 600)
        foreign, foreign_csrf = store.issue(f.foreign_token, 600)
        with httpx.Client(transport=httpx.MockTransport(f.respond), trust_env=False,
                          follow_redirects=False) as client:
            verifier = LoanHubStaffVerifier(origin=API, public_key=f.key.public_key(),
                batlokoa_company_id=f.company, client=client, company_lending=True)
            app = FastAPI()
            app.state.staff_login_config = staff_login_routes.StaffLoginConfig(PUBLIC, API, verifier, store, client)
            app.state.lending_mode = "read"
            app.include_router(company_lending.router)
            if compiled:
                await review_compiled_browser(app, credential=session, proof=csrf, foreign=foreign,
                    foreign_proof=foreign_csrf, staff_lending=True)
                assert f.searches == ["", "fixture-failure", "", "fixture-failure"], f.searches
                assert f.loan_borrowers == [str(f.borrower)]
                assert f.profile_accounts == [str(f.account), str(f.account), str(f.second_account)]
                assert f.first_profile_started.is_set() and f.release_first_profile.is_set()
                assert f.foreign_user in f.identity_reads and f.user in f.identity_reads
            else:
                app.include_router(staff_login_routes.router)
                def cookies(credential, proof):
                    return {staff_login_routes.COOKIE: credential, staff_login_routes.CSRF_COOKIE: proof}
                async with browser(app, cookies=cookies(foreign, foreign_csrf)) as remote:
                    denied = await remote.post(DESK+"clients", json={}, headers={"x-csrf-token": foreign_csrf})
                    assert denied.status_code == 401 and not f.provider_reads
                async with browser(app, cookies=cookies(session, csrf)) as remote:
                    current = await remote.get("/api/v1/staff/session")
                    assert current.status_code == 200 and current.json()["branch_ids"] == [str(f.branch)]
                    denied = await remote.post(DESK+"clients", json={}, headers={"x-csrf-token": "synthetic-wrong"})
                    assert denied.status_code == 403 and not f.provider_reads

                    async def read(op, payload=None):
                        response = await remote.post(DESK+op, json=payload or {}, headers={"x-csrf-token": csrf})
                        assert "no-store" in response.headers["cache-control"]
                        return response

                    screen = await remote.get(DESK+"workspace.html")
                    assert screen.status_code == 200 and "frame-ancestors 'self'" in screen.headers["content-security-policy"]
                    assert "no-store" in screen.headers["cache-control"]
                    dashboard = await read("dashboard-overview")
                    assert dashboard.status_code == 200 and dashboard.json()["book"]["items"][0]["balance"] == "120.01"
                    access = dashboard.json()["access"]
                    assert not any(access[k] for k in ("write", "cash", "verify_kyc", "create_staff"))
                    assert FOREIGN_MARKER.encode() not in dashboard.content
                    clients = await read("clients")
                    assert clients.status_code == 200
                    assert [row["account_reference"] for row in clients.json()["rows"]] == [FIRST_REF, SECOND_REF]
                    assert PRIVATE_MARKER.encode() not in clients.content
                    target = {"target": str(f.account)}
                    kyc = await read("kyc", target)
                    assert kyc.status_code == 200 and kyc.json()["identity_verified"] is True
                    loans = await read("client-loans", target)
                    assert loans.status_code == 200
                    loan, = loans.json()["rows"]
                    assert (loan["loan_reference"], loan["balance"]) == (LOAN_REF, "120.01")
                    assert [row["total_due"] for row in loan["schedule"]] == ["120.01"]
                    assert PRIVATE_MARKER.encode() not in loans.content
                    documents = await read("documents", target)
                    assert documents.status_code == 200 and documents.json()["rows"][0]["reference"] == DOCUMENT_REF
                    assert PRIVATE_MARKER.encode() not in documents.content
                    second = await read("documents", {"target": str(f.second_account)})
                    assert second.status_code == 200 and second.json()["rows"] == []
                    failed = await read("clients", {"search": "fixture-failure"})
                    assert failed.status_code == 403 and FOREIGN_MARKER.encode() not in failed.content
                    assert (await read("clients", {"search": "fixture-failure"})).json() == clients.json()
                    f.wrong_borrower = True
                    failed = await read("client-loans", target)
                    assert failed.status_code == 502 and FOREIGN_MARKER.encode() not in failed.content
                    f.wrong_borrower = False
                    f.wrong_profile = True
                    failed = await read("documents", target)
                    assert failed.status_code == 403 and DOCUMENT_REF.encode() not in failed.content
                    f.wrong_profile = False
                    # Explicitly use the legitimate cashier-capable branch
                    # manager in read mode; no provider POST may leave Desk.
                    f.role = "branch_manager"
                    for op, payload in (("preview", {"target":str(f.loan_id), "amount":"10.00"}),
                            ("repay", {"target":str(f.loan_id), "amount":"10.00"}),
                            ("disburse", {"target":str(f.loan_id)}), ("settle", {"target":str(f.loan_id)}),
                            ("quote", {"target":str(f.loan_id)}), ("register", {}),
                            ("verify-kyc", target), ("issue-access", target)):
                        assert (await read(op, payload)).status_code == 403, op
                    f.role = "loan_officer"
                    # The read is in flight at the exact provider boundary.
                    # A second store object revokes the real persisted cookie.
                    separate = PostgresStaffSessionStore(runtime.connect, keys=store_keys,
                                                           active_key_id="review")
                    f.on_profile = lambda: separate.revoke(session)
                    late = await read("documents", target)
                    assert late.status_code == 401 and DOCUMENT_REF.encode() not in late.content
                    assert PRIVATE_MARKER.encode() not in late.content
                async with browser(app, cookies=cookies(session, csrf)) as replay:
                    assert (await replay.get("/api/v1/staff/session")).status_code == 401
                    assert (await replay.post(DESK+"clients", json={}, headers={"x-csrf-token": csrf})).status_code == 401
            assert store.resolve(session) is None and store.resolve(foreign) is None
    print("Persistent staff lending: staged gateway, exact scoped reads, no provider writes, durable session denial passed")


@pytest.mark.asyncio
async def test_quarantined_auth_backup_recovery_rejects_stale_credentials(local_database):
    """Exercise actual PostgreSQL archives and stores entirely in the private cluster.

    A full stale backup is deliberately inspected in quarantine, never served.
    The second archive preserves the latest synthetic durable evidence while
    excluding transient authentication rows. This tests a recovery boundary,
    NOT a recipe to restore any existing database or reconcile real link data.
    """
    from contextlib import asynccontextmanager
    from backend.app.oidc_login import PendingLogin
    from backend.app.sessions import SessionDenied
    from loanhub.persistence_preflight import inspect_recovery_state, RECOVERY_EPHEMERAL

    schema, make_pool, admin = local_database
    staff_schema = "integrated_recovery_staff_" + uuid4().hex
    pool = await make_pool()
    sessions = PostgresSessionStore(pool, schema=schema)
    links = PostgresCustomerLinkStore(pool, schema=schema)
    tenant, borrower, subject, other = (uuid4() for _ in range(4))
    sid = uuid4()
    old_keys = {"fixture_old": secrets.token_bytes(32)}
    new_keys = {"fixture_new": secrets.token_bytes(32)}
    old_oidc_key, new_oidc_key = Fernet.generate_key(), Fernet.generate_key()
    token = "synthetic-recovery-" + secrets.token_urlsafe(32)
    pending = PendingLogin(*(secrets.token_urlsafe(32) for _ in range(3)))

    def claims(sub, central_sid):
        now = int(time.time())
        return CentralAccessClaims(iss=ISSUER, aud="review", sub=str(sub),
                                   sid=str(central_sid), iat=now, exp=now+600, token_use="access")

    def proof(value, company, client):
        assert (value, company, client) == (token, str(tenant), str(borrower))
        now = datetime.now(timezone.utc)
        return BorrowerAccountEvidence(company, client, "borrower", True, True,
                                       now, now+timedelta(minutes=5))

    def vault(connect, keys, key_id):
        return PersistentBorrowerVault(connect, company=tenant, issuer=ISSUER, keys=keys,
                                       active_key_id=key_id, verify_token_for=proof, schema=schema)

    def source_connect():
        return psycopg.connect(URL)

    def recovery_reports(connect):
        return (inspect_recovery_state(connect, schema=schema, scope="customer"),
                inspect_recovery_state(connect, schema=staff_schema, scope="staff"))

    pgbin = Path(os.environ["PERSISTENCE_REVIEW_PGBIN"]).resolve()
    # The runner validates a Unix socket in its own no-network namespace.
    # Never accept a different host/port, environment DSN or destination DB.
    common = ["--host", SOCKET, "--port", "55439", "--username", "batlokoa_review", "--no-password"]
    def pgtool(name, *args):
        assert name in ("pg_dump", "pg_restore")
        subprocess.run([str(pgbin / name), *common, *args], check=True,
                       timeout=30, capture_output=True, env={"LC_ALL": "C"})

    @asynccontextmanager
    async def restored_database(archive):
        name = "integrated_recovery_" + uuid4().hex
        await admin.execute(f'CREATE DATABASE "{name}"')
        restored_pool = None
        try:
            pgtool("pg_restore", "--dbname", name, "--no-owner", "--no-privileges",
                   "--exit-on-error", str(archive))
            restored_pool = await asyncpg.create_pool(URL, database=name, min_size=1, max_size=2)
            def connect():
                return psycopg.connect(URL, dbname=name)
            def staff_connect():
                return psycopg.connect(URL, dbname=name, options=f"-c search_path=pg_catalog,{staff_schema}")
            yield restored_pool, connect, staff_connect, name
        finally:
            if restored_pool is not None:
                await restored_pool.close()
            await admin.execute(f'DROP DATABASE "{name}"')

    await links.bind_once(issuer=ISSUER, subject=str(subject), tenant_id=tenant, borrower_id=borrower,
                          proof_id="synthetic-recovery-proof-a", consent_reference="synthetic-recovery-consent-a")
    await links.bind_once(issuer=ISSUER, subject=str(other), tenant_id=tenant, borrower_id=other,
                          proof_id="synthetic-recovery-proof-b", consent_reference="synthetic-recovery-consent-b")
    customer = await sessions.issue(claims=claims(subject, sid), tenant_id=tenant)
    active = await sessions.resolve(customer.session_token)
    assert active is not None and vault(source_connect, old_keys, "fixture_old").provision(active, token)
    old_oidc = PostgresOidcTransactionStore(pool, encryption_key=old_oidc_key, schema=schema)
    await old_oidc.save(pending, expires_seconds=300)

    with restricted_staff_runtime(staff_schema) as runtime, tempfile.TemporaryDirectory(
            prefix="auth-recovery-", dir=str(Path(SOCKET).parent)) as directory:
        staff = PostgresStaffSessionStore(runtime.connect, keys=old_keys, active_key_id="fixture_old")
        staff_cookie, _ = staff.issue("synthetic-staff-credential", 600)
        source_reports = recovery_reports(source_connect)
        assert source_reports[0].nonempty_relations == RECOVERY_EPHEMERAL["customer"]
        assert source_reports[1].nonempty_relations == RECOVERY_EPHEMERAL["staff"]
        stale_archive = Path(directory) / "before-revocation.dump"
        dump_args = ["--dbname", "batlokoa_review", "--format=custom",
                     "--schema", schema, "--schema", staff_schema]
        pgtool("pg_dump", *dump_args, "--file", str(stale_archive))

        # The trusted synthetic origin now has revocations and consumed login
        # evidence newer than the stale backup.
        assert await sessions.revoke_central_session(sid) == 1
        assert await links.revoke_self(issuer=ISSUER, subject=str(other), tenant_id=tenant,
                                       reason="Synthetic recovery revocation")
        assert await old_oidc.consume(state=pending.state) == pending
        staff.revoke(staff_cookie)
        assert await sessions.resolve(customer.session_token) is None
        assert staff.resolve(staff_cookie) is None and await old_oidc.consume(state=pending.state) is None

        async with restored_database(stale_archive) as (stale_pool, connect, staff_connect, _):
            reports = recovery_reports(connect)
            assert not reports[0].ready and reports[0].nonempty_relations == RECOVERY_EPHEMERAL["customer"]
            assert not reports[1].ready and reports[1].nonempty_relations == RECOVERY_EPHEMERAL["staff"]
            # A naive restore resurrects authentication inside this quarantine.
            # No app/HTTP server or provider is started. The gate must reject it.
            stale_sessions = PostgresSessionStore(stale_pool, schema=schema)
            revived = await stale_sessions.resolve(customer.session_token)
            assert revived is not None
            assert vault(connect, old_keys, "fixture_old")(revived).token == token
            assert PostgresStaffSessionStore(staff_connect, keys=old_keys,
                active_key_id="fixture_old").resolve(staff_cookie) is not None
            assert await PostgresOidcTransactionStore(stale_pool, encryption_key=old_oidc_key,
                schema=schema).consume(state=pending.state) == pending

        # This fixture's latest authoritative source is still available and
        # quiescent. Keep its latest link/events/central revocations; exclude
        # *data* (not structure) from the four transient relations. A real
        # stale source would require independent reconciliation before use.
        retained = ("customer_account_links", "customer_account_link_events",
                    "customer_central_session_revocations")
        latest = {name: [tuple(r) for r in await admin.fetch(f'SELECT * FROM "{schema}"."{name}" ORDER BY 1')]
                  for name in retained}
        assert [len(latest[name]) for name in retained] == [2, 3, 1]
        clean_archive = Path(directory) / "latest-durable-evidence.dump"
        excludes = [f"--exclude-table-data={schema}.{name}" for name in RECOVERY_EPHEMERAL["customer"]]
        excludes += [f"--exclude-table-data={staff_schema}.{name}" for name in RECOVERY_EPHEMERAL["staff"]]
        pgtool("pg_dump", *dump_args, *excludes, "--file", str(clean_archive))

        async with restored_database(clean_archive) as (clean_pool, connect, staff_connect, recovered_database):
            reports = recovery_reports(connect)
            assert all(r.ready for r in reports), reports
            for name in retained:
                rows = await clean_pool.fetch(f'SELECT * FROM "{schema}"."{name}" ORDER BY 1')
                assert [tuple(r) for r in rows] == latest[name]
            restored_sessions = PostgresSessionStore(clean_pool, schema=schema)
            restored_vault = vault(connect, new_keys, "fixture_new")
            restored_staff = PostgresStaffSessionStore(staff_connect, keys=new_keys, active_key_id="fixture_new")
            restored_oidc = PostgresOidcTransactionStore(clean_pool, encryption_key=new_oidc_key, schema=schema)
            assert await restored_sessions.resolve(customer.session_token) is None
            assert restored_vault(active) is None
            assert restored_staff.resolve(staff_cookie) is None
            assert await restored_oidc.consume(state=pending.state) is None
            with pytest.raises(SessionDenied):
                await restored_sessions.issue(claims=claims(subject, sid), tenant_id=tenant)
            with pytest.raises(SessionDenied):
                await restored_sessions.issue(claims=claims(other, uuid4()), tenant_id=tenant)

            # Fresh synthetic sign-in can use the preserved active link with
            # a new central SID, new cookie and new managed-key fixture.
            fresh = await restored_sessions.issue(claims=claims(subject, uuid4()), tenant_id=tenant)
            fresh_session = await restored_sessions.resolve(fresh.session_token)
            assert fresh_session is not None and fresh.session_token != customer.session_token
            assert restored_vault.provision(fresh_session, token)
            assert restored_vault(fresh_session).token == token
            fresh_staff_cookie, _ = restored_staff.issue("synthetic-new-staff-credential", 600)
            assert fresh_staff_cookie != staff_cookie and restored_staff.resolve(fresh_staff_cookie) is not None
            next_pending = PendingLogin(*(secrets.token_urlsafe(32) for _ in range(3)))
            await restored_oidc.save(next_pending, expires_seconds=60)
            assert await restored_oidc.consume(state=next_pending.state) == next_pending
            assert await restored_oidc.consume(state=next_pending.state) is None
            assert not all(r.ready for r in recovery_reports(connect))  # not normal health

            # A verifier must never claim empty when RLS hides actual rows.
            reader = "fixture_recovery_reader_" + uuid4().hex
            ident = f'"{reader}"'
            populate = f'"{schema}".customer_sessions'
            with connect() as owner:
                owner.execute(f"CREATE ROLE {ident} LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOBYPASSRLS NOINHERIT")
                owner.execute(f'GRANT USAGE ON SCHEMA "{schema}" TO {ident}')
                for name in RECOVERY_EPHEMERAL["customer"]:
                    owner.execute(f'GRANT SELECT ON "{schema}"."{name}" TO {ident}')
                owner.execute(f"ALTER TABLE {populate} ENABLE ROW LEVEL SECURITY")
                owner.execute(f"CREATE POLICY fixture_hide_recovery ON {populate} FOR SELECT TO {ident} USING (false)")
            try:
                def filtered_connect():
                    # DSN and dbname originate from the self-created restored DB.
                    return psycopg.connect(URL, dbname=recovered_database, user=reader)
                with filtered_connect() as hidden:
                    assert hidden.execute(f"SELECT EXISTS (SELECT 1 FROM {populate})").fetchone() == (False,)
                hidden = inspect_recovery_state(filtered_connect, schema=schema, scope="customer")
                assert not hidden.ready and not hidden.inspection_available
            finally:
                with connect() as owner:
                    owner.execute(f"DROP POLICY fixture_hide_recovery ON {populate}")
                    owner.execute(f"DROP OWNED BY {ident}")
                    owner.execute(f"DROP ROLE {ident}")


@pytest.mark.asyncio
async def test_cross_driver_storage_pair_rejects_independent_database(
        local_database, restricted_runtime, monkeypatch):
    """Real database-local lock challenge; only the freshly created test cluster."""
    from loanhub.persistence_preflight import inspect_storage_pair, PAIR_LOCK_SYNC, COLUMNS
    schema, _, admin = local_database
    pool = await restricted_runtime.make_pool()
    role = restricted_runtime.role
    async def probe(connect=restricted_runtime.connect, *, name=schema, sync_role=role):
        return await inspect_storage_pair(pool, connect, schema=name,
            expected_async_role=role, expected_sync_role=sync_role)

    # Keep the randomly generated synthetic challenge fixed only in this test
    # to demonstrate that no transaction-level lock leaks on either outcome.
    challenge = secrets.randbits(63)
    original = secrets.randbits
    monkeypatch.setattr(secrets, "randbits", lambda bits: challenge if bits == 63 else original(bits))
    good = await probe()
    assert good.ready, good
    with restricted_runtime.connect() as fresh, fresh.transaction():
        assert fresh.execute(PAIR_LOCK_SYNC, (challenge,)).fetchone() == (True,)
        # Independent async connection cannot take the same lock. The probe
        # fails instead of waiting or retrying and cannot release our lock.
        held = await probe()
        assert not held.ready and held.failure == "challenge_unavailable", held
        with restricted_runtime.connect() as peer, peer.transaction():
            assert peer.execute(PAIR_LOCK_SYNC, (challenge,)).fetchone() == (False,)
    assert (await probe()).ready

    assert (await probe(name="missing_fixture")).failure == "relation_binding"
    assert (await probe(sync_role="wrong_fixture_role")).failure == "login_identity"
    assert (await probe(lambda: psycopg.connect(URL))).failure == "login_identity"

    # A second database in the same local cluster with the identical schema
    # and relation names plus the correct runtime login is NOT the same
    # database. The lock namespace, not a schema-name assertion, exposes it.
    other = "integrated_pair_" + uuid4().hex
    await admin.execute(f'CREATE DATABASE "{other}"')
    try:
        with psycopg.connect(URL, dbname=other) as owner:
            owner.execute(f'CREATE SCHEMA "{schema}"')
            for name in ("001_customer_account_links", "002_customer_sessions",
                         "003_oidc_login_transactions", "004_customer_grants"):
                owner.execute(Path("backend/migrations", name + ".sql").read_text()
                              .replace('"public".', f'"{schema}".'))
            owner.execute(f'GRANT USAGE ON SCHEMA "{schema}" TO "{role}"')
        def different():
            return psycopg.connect(URL, dbname=other, user=role)
        wrong = await probe(different)
        assert not wrong.ready and wrong.failure == "lock_domain_mismatch", wrong
        # Wrong target tries and acquires its own copy of the lock, then must
        # release it as well as the original async lock when rejecting it.
        with different() as conn, conn.transaction():
            assert conn.execute(PAIR_LOCK_SYNC, (challenge,)).fetchone() == (True,)
        assert (await probe()).ready
    finally:
        await admin.execute(f'DROP DATABASE "{other}"')

    # Verify the entire pairing rehearsal touched no authentication rows.
    for relation in COLUMNS:
        assert await admin.fetchval(f'SELECT count(*) FROM "{schema}"."{relation}"') == 0
