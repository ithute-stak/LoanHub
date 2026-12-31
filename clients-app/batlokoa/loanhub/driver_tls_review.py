"""Mandatory physical-driver TLS rehearsal in a second disposable cluster.

This module is staged into the isolated CI workspace, not the gateway image.
The first cluster remains Unix-socket-only. This test refuses any non-loopback
network interface/hostname and opens only a private TLS fixture listener.
No production database, external DNS, provider or customer record is used.
"""
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import subprocess
import tempfile
import time
from uuid import uuid4

import asyncpg
import jwt
import psycopg
from psycopg import sql
import pytest

from backend.app.borrower_portal import SessionCredential
from backend.app.link_store import PostgresCustomerLinkStore
from backend.app.sessions import SessionDenied
from loanhub import customer_bootstrap as customer, staff_bootstrap as staff
from loanhub.persistence_preflight import (
    inspect_persistence_schema, inspect_runtime_permissions, inspect_staff_runtime,
    inspect_storage_pair,
)
from test_persistent_review import SOCKET
from tls_review_material import (
    DB, ADMIN, C_ROLE, S_ROLE, C_SCHEMA, S_SCHEMA, PORT,
    _private_write, _certificate, _mounts, _sync_tls, grant_fixture_customer_runtime,
)

def _loopback_aliases():
    # The runner has already asserted no default route and one link. Repeat
    # the interface check before starting any listener. Select two aliases
    # that are *already* in /etc/hosts, never write host/DNS configuration.
    assert os.geteuid() != 0
    assert {name for _,name in socket.if_nameindex()} == {"lo"}
    aliases = {}
    for line in Path("/etc/hosts").read_text().splitlines():
        columns = line.split("#",1)[0].split()
        if len(columns)<2:
            continue
        address = ipaddress.ip_address(columns[0])
        for alias in columns[1:]:
            aliases.setdefault(alias,set()).add(str(address))
    candidates = []
    for alias,addresses in aliases.items():
        if (not staff._host(alias) or not address_loopback(addresses)):
            continue
        # Only aliases explicitly listed as loopback are queried. The
        # namespace has no external interface; verify the resolver did not
        # widen the address set. Check the address family is usable.
        try:
            resolved={item[4][0] for item in socket.getaddrinfo(alias,PORT,type=socket.SOCK_STREAM)}
            if not resolved or not resolved <= addresses or not address_loopback(resolved):
                continue
            for value in resolved:
                family=socket.AF_INET6 if ":" in value else socket.AF_INET
                with socket.socket(family,socket.SOCK_STREAM) as probe:
                    probe.bind((value,0))
        except OSError:
            continue
        candidates.append((alias,resolved))
    for index,(host,targets) in enumerate(candidates):
        for alternate,other in candidates[index+1:]:
            if targets==other:
                return host,alternate,sorted(targets)
    raise AssertionError("Two existing resolvable loopback-only host aliases are required for the TLS review")


def address_loopback(addresses):
    return bool(addresses) and all(ipaddress.ip_address(item).is_loopback for item in addresses)


@asynccontextmanager
async def _cluster(root, addresses, certificate, private_key):
    """Entirely new cluster, loopback-only TCP, local socket for fixture owner."""
    assert address_loopback(addresses) and {name for _,name in socket.if_nameindex()}=={"lo"}
    parent=Path(SOCKET).parent.resolve()
    assert root.resolve().parent==parent and root.name.startswith("tls-review-")
    assert root.is_dir() and not any(root.iterdir())
    pgbin=Path(os.environ["PERSISTENCE_REVIEW_PGBIN"]).resolve()
    initdb,pgctl=pgbin/"initdb",pgbin/"pg_ctl"
    assert initdb.is_file() and pgctl.is_file()
    data=root/"data"
    # Reuse only the already private, short review socket directory with a
    # different port/socket filename. Nested Linux AF_UNIX paths can exceed
    # PostgreSQL's 107-byte limit on the hosted runner. The two clusters
    # retain distinct data directories, users, ports and connection ACLs.
    sock=Path(SOCKET).resolve()
    mode=sock.stat()
    assert stat.S_ISDIR(mode.st_mode) and mode.st_uid==os.geteuid()
    assert stat.S_IMODE(mode.st_mode)==0o700
    assert not (sock/f".s.PGSQL.{PORT}").exists()
    assert not (sock/f".s.PGSQL.{PORT}.lock").exists()
    assert len(os.fsencode(sock/f".s.PGSQL.{PORT}"))<=107
    assert "'" not in str(sock) and "\n" not in str(sock)
    subprocess.run([str(initdb),"-D",str(data),"--no-locale","--encoding=UTF8",
                    "--auth-local=trust","--auth-host=reject","-U",ADMIN],
                   check=True,timeout=30,stdout=subprocess.DEVNULL)
    _private_write(data/"server.crt",certificate)
    _private_write(data/"server.key",private_key)
    # A separate database and restricted fixture roles are the only remote
    # (loopback) HBA entries. The owner can connect only to the private socket.
    hba=("local all all trust\n"
         "hostnossl all all 127.0.0.0/8 reject\n"
         "hostnossl all all ::1/128 reject\n"
         f"hostssl {DB} {C_ROLE},{S_ROLE} 127.0.0.0/8 scram-sha-256\n"
         f"hostssl {DB} {C_ROLE},{S_ROLE} ::1/128 scram-sha-256\n"
         "host all all all reject\n")
    _private_write(data/"pg_hba.conf",hba.encode())
    with (data/"postgresql.conf").open("a") as output:
        output.write(f"\nlisten_addresses = '{','.join(addresses)}'\nport = {PORT}\n"
                     f"unix_socket_directories = '{sock}'\nunix_socket_permissions = 0700\n"
                     "ssl = on\nssl_cert_file = 'server.crt'\nssl_key_file = 'server.key'\n"
                     "ssl_min_protocol_version = 'TLSv1.2'\npassword_encryption = 'scram-sha-256'\n")
    admin=None
    try:
        try:
            subprocess.run([str(pgctl),"-D",str(data),"-l",str(root/"postgres.log"),"-w","start"],
                           check=True,timeout=30,stdout=subprocess.DEVNULL)
        except subprocess.CalledProcessError:
            # Only startup diagnostics, before synthetic passwords/DDL exist.
            # Keep the reason visible even when the disposable root is removed.
            log=root/"postgres.log"
            if log.is_file():
                print(log.read_text(errors="replace")[-4000:])
            raise
        owner=await asyncpg.connect(host=str(sock),port=PORT,user=ADMIN,database="postgres",timeout=5)
        try:
            await owner.execute(f'CREATE DATABASE "{DB}"')
        finally:
            await owner.close()
        admin=await asyncpg.connect(host=str(sock),port=PORT,user=ADMIN,database=DB,timeout=5)
        assert await admin.fetchval("SELECT inet_client_addr() IS NULL")
        assert await admin.fetchval("SELECT current_database()")==DB
        yield admin, str(sock)
    finally:
        if admin is not None:
            await admin.close()
        if (data/"postmaster.pid").exists():
            subprocess.run([str(pgctl),"-D",str(data),"-w","-m","immediate","stop"],
                           check=True,timeout=30,stdout=subprocess.DEVNULL)


async def _provision(admin, c_password, s_password):
    assert await admin.fetchval("SELECT current_user")==ADMIN
    assert await admin.fetchval("SELECT current_database()")==DB
    # These names and random URL-safe secrets exist only in this brand new
    # cluster; the explicit checks above precede every fixture DDL.
    for role,password in ((C_ROLE,c_password),(S_ROLE,s_password)):
        assert re.fullmatch(r"[A-Za-z0-9_-]{64}",password)
        query=sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
            "NOINHERIT NOBYPASSRLS PASSWORD {}").format(sql.Identifier(role),sql.Literal(password))
        await admin.execute(query.as_string())
    await admin.execute(f'REVOKE TEMP ON DATABASE "{DB}" FROM PUBLIC')
    await admin.execute(f'CREATE SCHEMA "{C_SCHEMA}"')
    for name in ("001_customer_account_links","002_customer_sessions","003_oidc_login_transactions","004_customer_grants"):
        await admin.execute(Path("backend/migrations",name+".sql").read_text().replace('"public".',f'"{C_SCHEMA}".'))
    await grant_fixture_customer_runtime(admin,C_SCHEMA,C_ROLE)
    await admin.execute(f'CREATE SCHEMA "{S_SCHEMA}"')
    async with admin.transaction():
        await admin.execute(f'SET LOCAL search_path="{S_SCHEMA}"')
        await admin.execute(Path("backend/app/staff_session_schema.sql").read_text())
    await admin.execute(f'GRANT USAGE ON SCHEMA "{S_SCHEMA}" TO "{S_ROLE}"')
    await admin.execute(f'''GRANT SELECT (session_digest,key_id,nonce,encrypted_record,expires_at),
        INSERT (session_digest,key_id,nonce,encrypted_record,issued_at,expires_at), DELETE
        ON "{S_SCHEMA}".staff_gateway_sessions TO "{S_ROLE}"''')


@pytest.mark.asyncio
async def test_physical_tls_drivers_restricted_combined_storage_restart_and_denial():
    host,alternate,addresses=_loopback_aliases()
    ca,certificate,private_key=_certificate(host)
    c_password,s_password=secrets.token_urlsafe(48),secrets.token_urlsafe(48)
    company,borrower,subject,sid=uuid4(),uuid4(),uuid4(),uuid4()
    env={"LOANHUB_BATLOKOA_COMPANY_ID":str(company)}
    parent=Path(SOCKET).parent.resolve()
    with tempfile.TemporaryDirectory(prefix="tls-review-",dir=parent) as directory:
        cluster=Path(directory)
        async with _cluster(cluster,addresses,certificate,private_key) as (admin,sock):
            await _provision(admin,c_password,s_password)
            c_root,s_root,c_plan,s_plan,signer=_mounts(cluster,host,company,ca,c_password,s_password)
            c=customer._assemble(c_root,env);s=staff._assemble(s_root,env)
            customer._check_combined(c,s)
            _sync_tls(c.vault._connect,C_ROLE,C_SCHEMA)
            _sync_tls(s.sessions._connect,S_ROLE,S_SCHEMA)
            assert inspect_staff_runtime(s.sessions._connect,schema=S_SCHEMA,expected_role=S_ROLE).ready
            owner_pool=await asyncpg.create_pool(host=sock,port=PORT,user=ADMIN,database=DB,min_size=1,max_size=1)
            try:
                await PostgresCustomerLinkStore(owner_pool,schema=C_SCHEMA).bind_once(
                    issuer=customer.ISSUER,subject=str(subject),tenant_id=company,borrower_id=borrower,
                    proof_id="synthetic-tls-proof",consent_reference="synthetic-tls-consent")
            finally:
                await owner_pool.close()
            async with c.pool.lifespan():
                async with c.pool.acquire() as conn:
                    assert await conn.fetchval("SELECT current_user")==C_ROLE
                    result=await conn.fetchrow("SELECT ssl,version FROM pg_stat_ssl WHERE pid=pg_backend_pid()")
                    assert result["ssl"] is True and result["version"] in ("TLSv1.2","TLSv1.3")
                    assert await conn.fetchval("SELECT current_schemas(true)::text[]")==["pg_catalog",C_SCHEMA]
                    with pytest.raises(asyncpg.InsufficientPrivilegeError):
                        await conn.fetchval(f'SELECT session_digest FROM "{S_SCHEMA}".staff_gateway_sessions')
                assert (await inspect_persistence_schema(c.pool,schema=C_SCHEMA)).ready
                permissions=await inspect_runtime_permissions(c.pool,schema=C_SCHEMA,expected_role=C_ROLE)
                assert permissions.ready,permissions
                pairing=await inspect_storage_pair(c.pool,c.vault._connect,schema=C_SCHEMA,
                    expected_async_role=C_ROLE,expected_sync_role=C_ROLE)
                assert pairing.ready,pairing
                with s.sessions._connect() as conn:
                    with pytest.raises(psycopg.errors.InsufficientPrivilege):
                        with conn.transaction():
                            conn.execute(f'SELECT id FROM "{C_SCHEMA}".customer_account_links')
                now=int(time.time())
                signed=jwt.encode(dict(iss=customer.ISSUER,aud=customer.AUDIENCE,sub=str(subject),sid=str(sid),
                    iat=now,nbf=now,exp=now+600,token_use="access"),signer,algorithm="RS256",
                    headers={"kid":"tls-review"})
                claims=c.auth.login.verifier.verify(signed)
                with pytest.raises(SessionDenied):
                    await c.auth.sessions.issue(claims=claims,tenant_id=uuid4())
                grant=await c.auth.sessions.issue(claims=claims,tenant_id=company)
                active=await c.auth.sessions.resolve(grant.session_token)
                assert active and active.context.customer_id==str(borrower)
                opaque="bp1_"+secrets.token_urlsafe(32)
                credential=SessionCredential(opaque,datetime.now(timezone.utc)+timedelta(minutes=3))
                # The upstream grant itself is synthetic; only the actual
                # persistent storage, encryption and TLS transport are real.
                assert c.vault.provision_linked(active,issue=lambda:credential,
                                                verify=lambda session,token:opaque if token==opaque else None)
                assert c.vault(active).token==opaque
                other=replace(active,context=replace(active.context,tenant_id=str(uuid4())))
                assert c.vault(other) is None
                staff_cookie,staff_csrf=s.sessions.issue("synthetic-staff-access",600)
            # Fresh independent assembly, same private mount and durable stores.
            restarted=customer._assemble(c_root,env);staff_restarted=staff._assemble(s_root,env)
            customer._check_combined(restarted,staff_restarted)
            async with restarted.pool.lifespan():
                assert (await restarted.auth.sessions.resolve(grant.session_token)).central_sid==sid
                assert restarted.vault(active).token==opaque
                assert restarted.auth.sessions._pool is not c.auth.sessions._pool
                assert await restarted.auth.sessions.resolve(staff_cookie) is None
                assert staff_restarted.sessions.resolve(grant.session_token) is None
                record=staff_restarted.sessions.resolve(staff_cookie)
                assert record.access_token=="synthetic-staff-access" and record.csrf_token==staff_csrf
                assert await restarted.auth.sessions.revoke_central_session(sid)==1
                assert await restarted.auth.sessions.resolve(grant.session_token) is None
                assert restarted.vault(active) is None
                staff_restarted.sessions.revoke(staff_cookie)
                assert staff_restarted.sessions.resolve(staff_cookie) is None

            # The private listener refuses plaintext, even for the correct
            # network identity and password. The alternate name resolves to
            # the very same loopback listener but is absent from its SAN.
            with pytest.raises(psycopg.OperationalError):
                psycopg.connect(host=host,port=PORT,dbname=DB,user=C_ROLE,password=c_password,
                                sslmode="disable",connect_timeout=5)
            with pytest.raises(asyncpg.PostgresError):
                await asyncpg.connect(host=host,port=PORT,database=DB,user=C_ROLE,password=c_password,
                                      ssl=False,timeout=5)
            def manifest(path,plan):
                _private_write(path/"registration.json",json.dumps(plan).encode())
            manifest(c_root,{**c_plan,"database_host":alternate})
            wrong=customer._assemble(c_root,env)
            with pytest.raises(psycopg.OperationalError):
                wrong.vault._connect()
            with pytest.raises((RuntimeError,asyncpg.PostgresError)):
                await wrong.pool._connect()
            manifest(s_root,{**s_plan,"database_host":alternate})
            with pytest.raises(psycopg.OperationalError):
                staff._assemble(s_root,env).sessions._connect()
            manifest(s_root,s_plan);manifest(c_root,c_plan)
            other_ca,_,_=_certificate(host)
            _private_write(c_root/"database-ca.pem",other_ca)
            manifest(c_root,{**c_plan,"database_ca_sha256":sha256(other_ca).hexdigest()})
            wrong=customer._assemble(c_root,env)
            with pytest.raises(psycopg.OperationalError):
                wrong.vault._connect()
            with pytest.raises((RuntimeError,asyncpg.PostgresError)):
                await wrong.pool._connect()
            _private_write(c_root/"database-ca.pem",ca);manifest(c_root,c_plan)
            _private_write(c_root/"database-password",secrets.token_urlsafe(48).encode())
            wrong=customer._assemble(c_root,env)
            with pytest.raises(psycopg.OperationalError):
                wrong.vault._connect()
            with pytest.raises(asyncpg.InvalidPasswordError):
                await wrong.pool._connect()
            # Recheck good identity/transport after the negative cases.
            _private_write(c_root/"database-password",c_password.encode())
            good=customer._assemble(c_root,env)
            _sync_tls(good.vault._connect,C_ROLE,C_SCHEMA)
            async with good.pool.lifespan():
                async with good.pool.acquire() as conn:
                    assert await conn.fetchval("SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()")
            print("Physical PostgreSQL TLS: verified asyncpg and psycopg, restricted roles/pairing, durable restart/revocation, plaintext/wrong-host/wrong-CA/password denial")
