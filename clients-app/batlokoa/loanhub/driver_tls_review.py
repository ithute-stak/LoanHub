"""Mandatory physical-driver TLS rehearsal in a second disposable cluster.

This module is staged into the isolated CI workspace, not the gateway image.
The first cluster remains Unix-socket-only. This test refuses any non-loopback
network interface/hostname and opens only a private TLS fixture listener.
No production database, external DNS, provider or customer record is used.
"""
import base64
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
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
import jwt
import psycopg
from psycopg import sql
import pytest

from backend.app.borrower_portal import SessionCredential
from backend.app.link_store import PostgresCustomerLinkStore
from backend.app.sessions import SessionDenied
from loanhub import customer_bootstrap as customer, staff_bootstrap as staff
from loanhub.gateway import API, PUBLIC
from loanhub.persistence_preflight import (
    inspect_persistence_schema, inspect_runtime_permissions, inspect_staff_runtime,
    inspect_storage_pair,
)
from test_persistent_review import SOCKET, grant_fixture_customer_runtime

DB = "batlokoa_tls_review"
ADMIN = "batlokoa_tls_owner"
C_ROLE, S_ROLE = "tls_customer_login", "tls_staff_login"
C_SCHEMA, S_SCHEMA = "tls_customer_schema", "tls_staff_schema"
PORT = 55440


def _private_write(path, data):
    path.write_bytes(data)
    path.chmod(0o600)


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


def _certificate(host):
    ca_key,server_key=(rsa.generate_private_key(public_exponent=65537,key_size=2048) for _ in range(2))
    now=datetime.now(timezone.utc)
    ca_name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,"Synthetic private PostgreSQL TLS review CA")])
    ca=(x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
        .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now-timedelta(hours=1)).not_valid_after(now+timedelta(hours=2))
        .add_extension(x509.BasicConstraints(ca=True,path_length=0),critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True,content_commitment=False,key_encipherment=False,
            data_encipherment=False,key_agreement=False,key_cert_sign=True,crl_sign=True,
            encipher_only=False,decipher_only=False),critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),critical=False)
        .sign(ca_key,hashes.SHA256()))
    subject=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,host)])
    leaf=(x509.CertificateBuilder().subject_name(subject).issuer_name(ca_name)
        .public_key(server_key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now-timedelta(hours=1)).not_valid_after(now+timedelta(hours=2))
        .add_extension(x509.BasicConstraints(ca=False,path_length=None),critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]),critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),critical=False)
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]),critical=False)
        .sign(ca_key,hashes.SHA256()))
    return (ca.public_bytes(serialization.Encoding.PEM),leaf.public_bytes(serialization.Encoding.PEM),
            server_key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption()))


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


def _mounts(root, host, company, ca, c_password, s_password):
    c_root,s_root=root/"customer",root/"staff"
    c_root.mkdir(mode=0o700);s_root.mkdir(mode=0o700)
    signer,hub=(rsa.generate_private_key(public_exponent=65537,key_size=2048) for _ in range(2))
    public=hub.public_key()
    pem=public.public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo)
    pin=sha256(public.public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
    row=json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signer.public_key()))
    row.update(kid="tls-review",alg="RS256",use="sig")
    jwks=json.dumps({"keys":[row]}).encode()
    metadata=json.dumps(dict(issuer=customer.ISSUER,authorization_endpoint=customer.ISSUER+"/fixture/authorize",
        token_endpoint=customer.ISSUER+"/fixture/token",jwks_uri=customer.ISSUER+"/fixture/keys",
        id_token_signing_alg_values_supported=["RS256"],response_types_supported=["code"],
        grant_types_supported=["authorization_code"],code_challenge_methods_supported=["S256"],
        token_endpoint_auth_methods_supported=["none"])).encode()
    common=dict(version=1,company_id=str(company),public_origin=PUBLIC,loanhub_origin=API,
        loanhub_key_sha256=pin,database_host=host,database_port=PORT,database_name=DB,
        database_ca_sha256=sha256(ca).hexdigest())
    c_plan=dict(**common,mode=customer.MODE,issuer=customer.ISSUER,client_id=customer.AUDIENCE,
        registered_callback=customer.CALLBACK,registered_by_operator=True,issuer_metadata_reviewed=True,
        proof_of_borrower_link_reviewed=True,persistent_session_policy_reviewed=True,
        existing_link_exchange_reviewed=True,issuer_metadata_sha256=sha256(metadata).hexdigest(),
        approved_jwks_sha256=sha256(jwks).hexdigest(),expected_schema=C_SCHEMA,expected_role=C_ROLE)
    s_plan=dict(**common,mode=staff.MODE,expected_schema=S_SCHEMA,expected_role=S_ROLE,
        staff_identity_reviewed=True,persistent_session_policy_reviewed=True,
        client_directory_reviewed=False,identity_review_reviewed=False)
    def ring():
        return json.dumps(dict(active_key_id="review",keys={
            "review":base64.b64encode(secrets.token_bytes(32)).decode()})).encode()
    for path,plan,password,files in (
        (c_root,c_plan,c_password,{"issuer-metadata.json":metadata,"approved-jwks.json":jwks,
            "oidc-state-key":Fernet.generate_key(),"grant-keys.json":ring(),
            "exchange-key":secrets.token_urlsafe(48).encode()}),
        (s_root,s_plan,s_password,{"session-keys.json":ring()}),
    ):
        for name,raw in {**files,"registration.json":json.dumps(plan).encode(),
                         "loanhub-public.pem":pem,"database-password":password.encode(),
                         "database-ca.pem":ca}.items():
            _private_write(path/name,raw)
    return c_root,s_root,c_plan,s_plan,signer


def _sync_tls(connect, role, schema):
    with connect() as conn:
        assert conn.execute("SELECT current_user,current_database()").fetchone()==(role,DB)
        info=conn.execute("SELECT ssl,version FROM pg_stat_ssl WHERE pid=pg_backend_pid()").fetchone()
        assert info[0] is True and info[1] in ("TLSv1.2","TLSv1.3")
        assert conn.execute("SELECT current_schemas(true)::text[]").fetchone()[0]==["pg_catalog",schema]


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
