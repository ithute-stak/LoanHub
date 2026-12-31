"""Test-only packaged gateway TLS admission; all material is disposable.

prepare: generate synthetic keys, private mounts and SQL for a new isolated DB.
verify: exercise the actual installed gateway with read-only mounts and no admin.
handoff-issue/revoke/deny: exercise three fresh packaged processes with the same
synthetic durable database, never sharing process memory or a writable mount.
Do not copy this module or its generated output into the release image.
"""
import asyncio
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import stat
import sys
import time
from uuid import UUID, uuid4

import jwt

from loanhub import customer_bootstrap as customer, staff_bootstrap as staff
from tls_review_material import (
    ADMIN, DB, C_ROLE, S_ROLE, C_SCHEMA, S_SCHEMA, PORT,
    _certificate, _mounts, _private_write, _sync_tls, customer_runtime_grants,
)

HOST = "batlokoa-tls-review"
OTHER = "batlokoa-tls-other"
COMPANY = UUID("00000000-0000-4000-8000-000000000002")
UNAPPROVED_ROLE = "tls_unapproved_login"
MIGRATIONS = ("001_customer_account_links", "002_customer_sessions",
              "003_oidc_login_transactions", "004_customer_grants")


def _loopback():
    assert os.geteuid() != 0
    assert {name for _, name in socket.if_nameindex()} == {"lo"}, "Review must have loopback only"


def _copy_variant(root, source, name, *, changes=None, files=None):
    dest = root / name
    shutil.copytree(source, dest)
    if changes:
        plan = json.loads((dest / "registration.json").read_bytes())
        _private_write(dest / "registration.json", json.dumps({**plan, **changes}).encode())
    for key, value in (files or {}).items():
        _private_write(dest / key, value)


def _schema_sql(migrations, staff_schema, passwords, subject, borrower):
    """Exact pinned schema files and shared synthetic ACL recipe; no live SQL."""
    rows = [f"REVOKE TEMP ON DATABASE {DB} FROM PUBLIC"]
    for role, password in zip((C_ROLE, S_ROLE, UNAPPROVED_ROLE), passwords):
        # Generated URL-safe literals only. Never accept supplied credentials.
        assert len(password) == 64 and password.isascii() and all(
            c.isalnum() or c in "_-" for c in password)
        rows.append(f"CREATE ROLE {role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    f"NOINHERIT NOBYPASSRLS PASSWORD '{password}'")
    rows.append(f'CREATE SCHEMA "{C_SCHEMA}"')
    for name in MIGRATIONS:
        rows.append((migrations / (name + ".sql")).read_text().replace('"public".', f'"{C_SCHEMA}".'))
    rows.extend(customer_runtime_grants(C_SCHEMA, C_ROLE))
    rows.extend((f'CREATE SCHEMA "{S_SCHEMA}"', f'SET search_path="{S_SCHEMA}"',
                 staff_schema.read_text(), "RESET search_path",
                 f'GRANT USAGE ON SCHEMA "{S_SCHEMA}" TO "{S_ROLE}"',
                 f'''GRANT SELECT (session_digest,key_id,nonce,encrypted_record,expires_at),
                     INSERT (session_digest,key_id,nonce,encrypted_record,issued_at,expires_at), DELETE
                     ON "{S_SCHEMA}".staff_gateway_sessions TO "{S_ROLE}"'''))
    # A seed link only for this random synthetic subject, tenant and borrower.
    # Neither runtime role can create the link.
    rows.append(f'''INSERT INTO "{C_SCHEMA}".customer_account_links
        (id,issuer,subject,tenant_id,borrower_id,proof_sha256,consent_sha256)
        VALUES ('{uuid4()}','{customer.ISSUER}','{subject}','{COMPANY}','{borrower}',
        '{sha256(b"synthetic-container-proof").hexdigest()}',
        '{sha256(b"synthetic-container-consent").hexdigest()}')''')
    return ";\n".join(row.strip().rstrip(";") for row in rows) + ";\n"


def prepare(root, migrations, staff_schema):
    _loopback()
    assert root.is_dir() and not any(root.iterdir())
    client, db = root / "client", root / "db"
    client.mkdir(mode=0o700)
    db.mkdir(mode=0o700)
    # Independent short-lived HTTPS identity for the test router. Never
    # reuse the PostgreSQL CA or expose its private key to the router/client.
    router, probe = root / "router", root / "probe"
    router.mkdir(mode=0o700)
    probe.mkdir(mode=0o700)
    web_ca, web_cert, web_key = _certificate("batlokoa.co.ls")
    wrong_web_ca, _, _ = _certificate("batlokoa.co.ls")
    _private_write(router / "server.crt", web_cert)
    _private_write(router / "server.key", web_key)
    _private_write(probe / "ca.pem", web_ca)
    _private_write(probe / "wrong-ca.pem", wrong_web_ca)
    ca, certificate, private_key = _certificate(HOST)
    c_pass, s_pass, wrong_role_password = (secrets.token_urlsafe(48) for _ in range(3))
    c_root, s_root, _, _, signer = _mounts(client, HOST, COMPANY, ca, c_pass, s_pass)
    _copy_variant(client, c_root, "foreign-host", changes={"database_host": OTHER})
    _copy_variant(client, s_root, "staff-foreign-host", changes={"database_host": OTHER})
    other_ca, _, _ = _certificate(HOST)
    _copy_variant(client, c_root, "foreign-ca", changes={"database_ca_sha256": sha256(other_ca).hexdigest()},
                  files={"database-ca.pem": other_ca})
    _copy_variant(client, c_root, "wrong-password", files={"database-password": secrets.token_urlsafe(48).encode()})
    _copy_variant(client, c_root, "wrong-pin", changes={"database_ca_sha256": "0" * 64})
    _copy_variant(client, c_root, "missing-customer-schema",
                  changes={"expected_schema": "missing_review_customer"})
    _copy_variant(client, s_root, "missing-staff-schema",
                  changes={"expected_schema": "missing_review_staff"})
    _copy_variant(client, c_root, "unapproved-role",
                  changes={"expected_role": UNAPPROVED_ROLE},
                  files={"database-password": wrong_role_password.encode()})
    subject, borrower, sid = uuid4(), uuid4(), uuid4()
    now = int(time.time())
    token = jwt.encode(dict(iss=customer.ISSUER, aud=customer.AUDIENCE, sub=str(subject), sid=str(sid),
                            iat=now, nbf=now, exp=now + 600, token_use="access"),
                       signer, algorithm="RS256", headers={"kid": "tls-review"})
    _private_write(client / "context.json", json.dumps(dict(borrower=str(borrower), sid=str(sid), token=token)).encode())
    # A separate central SID is needed because the original verify gate revokes
    # its own SID. Both short-lived proofs refer to the same synthetic link.
    next_sid = uuid4()
    next_token = jwt.encode(dict(iss=customer.ISSUER, aud=customer.AUDIENCE, sub=str(subject),
                                sid=str(next_sid), iat=now, nbf=now, exp=now + 600,
                                token_use="access"), signer, algorithm="RS256",
                            headers={"kid": "tls-review"})
    _private_write(client / "handoff-context.json",
                   json.dumps(dict(borrower=str(borrower), sid=str(next_sid), token=next_token)).encode())
    web_sid = uuid4()
    web_token = jwt.encode(dict(iss=customer.ISSUER, aud=customer.AUDIENCE, sub=str(subject),
                               sid=str(web_sid), iat=now, nbf=now, exp=now + 600,
                               token_use="access"), signer, algorithm="RS256",
                           headers={"kid": "tls-review"})
    _private_write(client / "http-context.json",
                   json.dumps(dict(borrower=str(borrower), sid=str(web_sid), token=web_token)).encode())
    # The prep container exits before the DB is started. Only the isolated
    # database receives its admin password and server private key.
    for name, value in {"admin-password": secrets.token_urlsafe(48).encode(),
                        "server.crt": certificate, "server.key": private_key,
                        "00-schema.sql": _schema_sql(migrations, staff_schema, (c_pass, s_pass, wrong_role_password), subject, borrower).encode()}.items():
        _private_write(db / name, value)
    # Official postgres image init scripts execute only for a fresh PGDATA.
    # The temporary provisioning server is socket-only. TLS is configured
    # for the final loopback listener, with no network access for the owner.
    config = f"""#!/bin/sh
set -eu
cp /docker-entrypoint-initdb.d/server.crt "$PGDATA/server.crt"
cp /docker-entrypoint-initdb.d/server.key "$PGDATA/server.key"
chmod 0600 "$PGDATA/server.crt" "$PGDATA/server.key"
cat > "$PGDATA/pg_hba.conf" <<'HBA'
local all all trust
hostnossl all all 127.0.0.0/8 reject
hostssl {DB} {C_ROLE},{S_ROLE},{UNAPPROVED_ROLE} 127.0.0.1/32 scram-sha-256
host all all all reject
HBA
cat >> "$PGDATA/postgresql.conf" <<'CONF'
listen_addresses = '127.0.0.1'
port = {PORT}
ssl = on
ssl_cert_file = 'server.crt'
ssl_key_file = 'server.key'
ssl_min_protocol_version = 'TLSv1.2'
password_encryption = 'scram-sha-256'
CONF
"""
    _private_write(db / "99-tls.sh", config.encode())
    (db / "99-tls.sh").chmod(0o700)
    print("Prepared ephemeral synthetic TLS fixtures")


@contextmanager
def denied(errors):
    try:
        yield
    except errors:
        return
    raise AssertionError("Expected denial, but the operation succeeded")


def _verify_restrictions(root):
    _loopback()
    assert os.getuid() == os.geteuid() == 10001
    fields = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    assert int(fields["CapEff"].strip(), 16) == 0
    assert fields["NoNewPrivs"].strip() == "1" and fields["Seccomp"].strip() == "2"
    for path in (Path("/srv"), root, customer.MOUNT, staff.MOUNT):
        assert os.statvfs(path).f_flag & os.ST_RDONLY, "Expected actual read-only root and fixture mounts"
    for path in (root, customer.MOUNT, staff.MOUNT):
        mode = path.stat()
        assert mode.st_uid == 10001 and stat.S_IMODE(mode.st_mode) == 0o700
    for module in (customer, staff):
        assert Path(module.__file__).resolve().is_relative_to(Path("/srv/loanhub"))
    for host in (HOST, OTHER):
        assert {r[4][0] for r in socket.getaddrinfo(host, PORT, type=socket.SOCK_STREAM)} == {"127.0.0.1"}


async def verify(root):
    # Import the actual packaged drivers and application, not mock substitutes.
    import asyncpg
    import fcntl
    import httpx
    import psycopg
    from backend.app.borrower_portal import SessionCredential
    from backend.app.sessions import SessionDenied
    from loanhub.persistence_preflight import (
        inspect_persistence_schema, inspect_runtime_permissions,
        inspect_staff_runtime, inspect_storage_pair,
    )
    _verify_restrictions(root)
    env = {"LOANHUB_BATLOKOA_COMPANY_ID": str(COMPANY)}
    assert os.environ.get("LOANHUB_BATLOKOA_COMPANY_ID") == str(COMPANY)
    ca = (customer.MOUNT / "database-ca.pem").read_bytes()
    # Prove the immutable CA path in the exact packaged kernel/seccomp/Python.
    with staff._sealed_ca_path(ca, sha256(ca).hexdigest()) as path:
        assert Path(path).read_bytes() == ca
        fd = int(path.rsplit("/", 1)[1])
        seals = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
        assert fcntl.fcntl(fd, fcntl.F_GET_SEALS) & seals == seals
        with denied(OSError):
            os.write(fd, b"x")
    with denied(OSError):
        os.fstat(fd)

    # Call the real fixed-path combined factory in the final, built image.
    app = customer.create_combined_app()
    auth = app.state.auth_route_config
    pool = auth.sessions._pool
    vault = auth.login.linked_grants.vault
    staff_sessions = app.state.staff_login_config.store
    context = json.loads((root / "context.json").read_bytes())
    sid = UUID(context["sid"])
    claims = auth.login.verifier.verify(context["token"])
    async with app.router.lifespan_context(app):
        _sync_tls(vault._connect, C_ROLE, C_SCHEMA)
        _sync_tls(staff_sessions._connect, S_ROLE, S_SCHEMA)
        assert inspect_staff_runtime(staff_sessions._connect, schema=S_SCHEMA, expected_role=S_ROLE).ready
        async with pool.acquire() as conn:
            result = await conn.fetchrow("SELECT ssl,version FROM pg_stat_ssl WHERE pid=pg_backend_pid()")
            assert result["ssl"] is True and result["version"] in ("TLSv1.2", "TLSv1.3")
            assert await conn.fetchval("SELECT current_user") == C_ROLE
            assert await conn.fetchval("SELECT current_schemas(true)::text[]") == ["pg_catalog", C_SCHEMA]
            with denied(asyncpg.InsufficientPrivilegeError):
                await conn.fetchval(f'SELECT session_digest FROM "{S_SCHEMA}".staff_gateway_sessions')
        assert (await inspect_persistence_schema(pool, schema=C_SCHEMA)).ready
        assert (await inspect_runtime_permissions(pool, schema=C_SCHEMA, expected_role=C_ROLE)).ready
        assert (await inspect_storage_pair(pool, vault._connect, schema=C_SCHEMA,
                    expected_async_role=C_ROLE, expected_sync_role=C_ROLE)).ready
        with staff_sessions._connect() as conn:
            with denied(psycopg.errors.InsufficientPrivilege):
                with conn.transaction():
                    conn.execute(f'SELECT id FROM "{C_SCHEMA}".customer_account_links')
        with denied(SessionDenied):
            await auth.sessions.issue(claims=claims, tenant_id=uuid4())
        grant = await auth.sessions.issue(claims=claims, tenant_id=COMPANY)
        active = await auth.sessions.resolve(grant.session_token)
        assert active and active.context.customer_id == context["borrower"]
        opaque = "bp1_" + secrets.token_urlsafe(32)
        credential = SessionCredential(opaque, datetime.now(timezone.utc) + timedelta(minutes=3))
        assert vault.provision_linked(active, issue=lambda: credential,
                                      verify=lambda session, token: opaque if token == opaque else None)
        assert vault(active).token == opaque
        assert vault(replace(active, context=replace(active.context, tenant_id=str(uuid4())))) is None
        staff_cookie, staff_csrf = staff_sessions.issue("synthetic-container-review", 600)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://batlokoa.co.ls") as client:
            assert (await client.get("/healthz")).status_code == 200
            assert (await client.post("/api/v1/payments/intents")).status_code == 503
            assert (await client.post("/api/v1/loans/applications")).status_code == 503

    # Fresh independent stores use the exact same read-only mounts.
    c, s = customer._assemble(customer.MOUNT, env), staff._assemble(staff.MOUNT, env)
    customer._check_combined(c, s)
    async with c.pool.lifespan():
        assert (await c.auth.sessions.resolve(grant.session_token)).central_sid == sid
        assert c.vault(active).token == opaque
        assert await c.auth.sessions.resolve(staff_cookie) is None
        assert s.sessions.resolve(grant.session_token) is None
        assert s.sessions.resolve(staff_cookie).csrf_token == staff_csrf
        assert await c.auth.sessions.revoke_central_session(sid) == 1
        assert await c.auth.sessions.resolve(grant.session_token) is None
        assert c.vault(active) is None
        s.sessions.revoke(staff_cookie)
        assert s.sessions.resolve(staff_cookie) is None

    # The real fixture listener is on the same address for both names;
    # alternate hostname is intentionally absent from SAN, unlike the pinned CA.
    password = (customer.MOUNT / "database-password").read_text()
    with denied(psycopg.OperationalError):
        psycopg.connect(host=HOST, port=PORT, dbname=DB, user=C_ROLE, password=password,
                        sslmode="disable", connect_timeout=5)
    with denied(asyncpg.PostgresError):
        await asyncpg.connect(host=HOST, port=PORT, database=DB, user=C_ROLE,
                              password=password, ssl=False, timeout=5)
    for name in ("foreign-host", "foreign-ca", "wrong-password"):
        wrong = customer._assemble(root / name, env)
        with denied(psycopg.OperationalError):
            wrong.vault._connect()
        if name == "wrong-password":
            with denied(asyncpg.InvalidPasswordError):
                await wrong.pool._connect()
        else:
            with denied((RuntimeError, asyncpg.PostgresError)):
                await wrong.pool._connect()
    with denied(psycopg.OperationalError):
        staff._assemble(root / "staff-foreign-host", env).sessions._connect()
    with denied(ValueError):
        customer._assemble(root / "wrong-pin", env)
    _sync_tls(c.vault._connect, C_ROLE, C_SCHEMA)
    async with c.pool.lifespan():
        async with c.pool.acquire() as conn:
            assert await conn.fetchval("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()")
    print("Packaged non-root/read-only gateway: actual sealed CA, both physical TLS drivers, restricted roles, "
          "persistent sessions/grant, tenant denial, revocation and negative TLS cases verified")


async def handoff(root, mode, handoff_file=None):
    """Real process exit / restart; only the synthetic client retains cookies.

    The app always uses its fixed bootstrap and installed stores. No issuer or
    LoanHub endpoint is contacted: the fixture signs the proof locally and the
    linked-grant credential is synthetic. No cookie/key value is printed to CI.
    """
    from backend.app.borrower_portal import SessionCredential
    from backend.app.identity import CustomerContext
    from backend.app.sessions import ActiveSession, SessionDenied

    _verify_restrictions(root)
    context = json.loads((root / ("http-context.json" if mode.startswith("http-")
                                  else "handoff-context.json")).read_bytes())
    sid = UUID(context["sid"])
    app = customer.create_combined_app()
    auth = app.state.auth_route_config
    staff_sessions = app.state.staff_login_config.store
    vault = auth.login.linked_grants.vault
    claims = auth.login.verifier.verify(context["token"])

    async with app.router.lifespan_context(app):
        if mode in ("handoff-issue", "http-issue"):
            grant = await auth.sessions.issue(claims=claims, tenant_id=COMPANY)
            active = await auth.sessions.resolve(grant.session_token, csrf_token=grant.csrf_token,
                                                 require_csrf=True)
            assert active and active.central_sid == sid
            assert active.context.customer_id == context["borrower"]
            opaque = "bp1_" + secrets.token_urlsafe(32)
            credential = SessionCredential(opaque, datetime.now(timezone.utc) + timedelta(minutes=3))
            assert vault.provision_linked(active, issue=lambda: credential,
                                          verify=lambda _, token: token if token == opaque else None)
            staff_token = secrets.token_urlsafe(32)
            staff_cookie, staff_csrf = staff_sessions.issue(staff_token, 600)
            # Only stdout redirected into the secure ephemeral handoff file.
            print(json.dumps(dict(customer=grant.session_token, csrf=grant.csrf_token,
                                  expiry=active.expires_at.isoformat(), opaque=opaque,
                                  staff=staff_cookie, staff_csrf=staff_csrf, staff_token=staff_token)))
            return

        assert handoff_file.is_file() and os.statvfs(handoff_file).f_flag & os.ST_RDONLY
        info = handoff_file.stat()
        assert info.st_uid == 10001 and stat.S_IMODE(info.st_mode) == 0o600
        saved = json.loads(handoff_file.read_bytes())
        expected = ActiveSession(CustomerContext(str(COMPANY), context["borrower"], claims.sub),
                                 sid, datetime.fromisoformat(saved["expiry"]))
        if mode == "handoff-revoke":
            active = await auth.sessions.resolve(saved["customer"], csrf_token=saved["csrf"],
                                                 require_csrf=True)
            assert active == expected
            assert vault(active).token == saved["opaque"]
            staff_record = staff_sessions.resolve(saved["staff"])
            assert staff_record and staff_record.csrf_token == saved["staff_csrf"]
            assert staff_record.access_token == saved["staff_token"]
            assert await auth.sessions.resolve(saved["customer"], csrf_token=saved["staff_csrf"],
                                               require_csrf=True) is None
            assert await auth.sessions.resolve(saved["staff"]) is None
            assert staff_sessions.resolve(saved["customer"]) is None
            assert vault(replace(active, context=replace(active.context, tenant_id=str(uuid4())))) is None
            assert await auth.sessions.revoke_central_session(sid) == 1
            staff_sessions.revoke(saved["staff"])
            print("Fresh packaged process resolved both sessions and grant, denied cross-portal/tenant/CSRF, revoked both")
        elif mode == "handoff-deny":
            assert await auth.sessions.resolve(saved["customer"], csrf_token=saved["csrf"],
                                               require_csrf=True) is None
            assert staff_sessions.resolve(saved["staff"]) is None
            assert vault(expected) is None
            with denied(SessionDenied):
                await auth.sessions.issue(claims=claims, tenant_id=COMPANY)
            print("Third packaged process denied revoked sessions, stored grant and central SID replay")
        elif mode == "http-deny":
            # The public HTTP logout revokes this one local session, not the
            # central identity or other portal's session. Verify recovery
            # from the same real database, in an independent process.
            assert await auth.sessions.resolve(saved["customer"], csrf_token=saved["csrf"],
                                               require_csrf=True) is None
            assert vault(expected) is None
            record = staff_sessions.resolve(saved["staff"])
            assert record and record.csrf_token == saved["staff_csrf"]
            staff_sessions.revoke(saved["staff"])
            print("Packaged HTTP logout invalidated local customer grant without revoking distinct staff session")
        else:
            raise ValueError("Unknown handoff phase")


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "prepare":
        prepare(*map(Path, sys.argv[2:]))
    elif len(sys.argv) == 3 and sys.argv[1] == "verify":
        asyncio.run(verify(Path(sys.argv[2])))
    elif len(sys.argv) == 3 and sys.argv[1] in ("handoff-issue", "http-issue"):
        asyncio.run(handoff(Path(sys.argv[2]), sys.argv[1]))
    elif len(sys.argv) == 4 and sys.argv[1] in ("handoff-revoke", "handoff-deny", "http-deny"):
        asyncio.run(handoff(Path(sys.argv[2]), sys.argv[1], Path(sys.argv[3])))
    else:
        raise SystemExit("Explicit isolated prepare/verify/handoff command required")
