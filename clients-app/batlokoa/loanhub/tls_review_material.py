"""Synthetic TLS fixture material shared only by isolated review tests.

Not copied into the gateway image. No secrets are persisted in source control.
"""
import base64
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import ipaddress
import re
import secrets

from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
import jwt

from loanhub import customer_bootstrap as customer, staff_bootstrap as staff
from loanhub.gateway import API, PUBLIC

DB = "batlokoa_tls_review"
ADMIN = "batlokoa_tls_owner"
C_ROLE, S_ROLE = "tls_customer_login", "tls_staff_login"
C_SCHEMA, S_SCHEMA = "tls_customer_schema", "tls_staff_schema"
PORT = 55440


def host_records(raw):
    """Collect only syntactically valid, explicit address records for review.

    Keep *all* valid addresses for each alias so the caller can reject any
    mixed non-loopback mapping. Never query an invalid or implicit record.
    """
    records = {}
    for line in raw.splitlines():
        columns = line.split("#", 1)[0].split()
        if len(columns) < 2:
            continue
        try:
            address = ipaddress.ip_address(columns[0])
        except ValueError:
            continue
        for alias in columns[1:]:
            records.setdefault(alias, set()).add(str(address))
    return records


def _private_write(path, data):
    path.write_bytes(data)
    path.chmod(0o600)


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


def customer_runtime_grants(schema, role):
    """Synthetic grant recipe shared by the Unix-socket and TLS rehearsals."""
    assert re.fullmatch(r"[a-z][a-z0-9_]{0,62}",schema)
    assert re.fullmatch(r"[a-z][a-z0-9_]{0,62}",role)
    ident, prefix = f'"{role}"', f'"{schema}".'
    yield (f'GRANT USAGE ON SCHEMA "{schema}" TO {ident}')
    yield (f"""GRANT SELECT (id,issuer,subject,tenant_id,borrower_id,revoked_at)
                           ON {prefix}customer_account_links TO {ident}""")
    yield (f"GRANT UPDATE (revoked_at) ON {prefix}customer_account_links TO {ident}")
    yield (f"ALTER TABLE {prefix}customer_account_links ENABLE ROW LEVEL SECURITY")
    yield (f"""CREATE POLICY fixture_runtime_read ON {prefix}customer_account_links
                           FOR SELECT TO {ident} USING (true)""")
    yield (f"""CREATE POLICY fixture_runtime_lock ON {prefix}customer_account_links
                           FOR UPDATE TO {ident} USING (true) WITH CHECK (false)""")
    yield (f"GRANT SELECT ON {prefix}customer_sessions TO {ident}")
    yield (f"""GRANT INSERT (id,link_id,central_sid,token_sha256,csrf_sha256,expires_at)
                           ON {prefix}customer_sessions TO {ident}""")
    yield (f"GRANT UPDATE (revoked_at) ON {prefix}customer_sessions TO {ident}")
    yield (f"GRANT SELECT ON {prefix}customer_central_session_revocations TO {ident}")
    yield (f"GRANT INSERT (central_sid) ON {prefix}customer_central_session_revocations TO {ident}")
    yield (f"GRANT SELECT, DELETE ON {prefix}oidc_login_transactions TO {ident}")
    yield (f"""GRANT INSERT (state_sha256,encrypted_payload,expires_at)
                           ON {prefix}oidc_login_transactions TO {ident}""")
    yield (f"GRANT SELECT ON {prefix}customer_grants TO {ident}")
    yield (f"""GRANT INSERT (link_id,central_sid,encrypted_payload,expires_at)
                           ON {prefix}customer_grants TO {ident}""")
    yield (f"""GRANT UPDATE (encrypted_payload,expires_at,revoked_at)
                           ON {prefix}customer_grants TO {ident}""")

    # Keep revoked records visible to SELECT FOR UPDATE, so the actual
    # vault can fail *before* an exchange for an already revoked grant.
    # A restrictive UPDATE USING predicate would hide that row from the
    # locking read. A fixture-only immutability trigger protects the
    # revoked record instead of altering any imported migration.
    yield (f'''
        CREATE FUNCTION {prefix}fixture_protect_revoked_auth() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$
        BEGIN
            IF OLD.revoked_at IS NOT NULL AND NEW IS DISTINCT FROM OLD THEN
                RAISE EXCEPTION 'Revoked authentication row is immutable' USING ERRCODE='42501';
            END IF;
            RETURN NEW;
        END;
        $$;
    ''')
    for table in ("customer_sessions", "customer_grants"):
        yield (f'''
            CREATE TRIGGER fixture_revoked_auth BEFORE UPDATE ON {prefix}{table}
            FOR EACH ROW EXECUTE FUNCTION {prefix}fixture_protect_revoked_auth()
        ''')



async def grant_fixture_customer_runtime(admin, schema, role):
    for statement in customer_runtime_grants(schema, role):
        await admin.execute(statement)

