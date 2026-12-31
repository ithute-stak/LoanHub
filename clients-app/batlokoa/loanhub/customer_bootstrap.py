"""Explicit, existing-link-only customer factory; no default activation.

The reviewed private mount pins the exact provider registration and public
keys plus one storage endpoint/role. No file is generated, no provider
discovery or network connection occurs at import or application assembly.
"""
import asyncio
import base64
import binascii
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from hmac import compare_digest
import os
from pathlib import Path
import re
import ssl

from .gateway import API, PUBLIC, tenant, _reviewed_issuer_endpoint
from .staff_bootstrap import (
    _ambient, _ca, _digest, _host, _identifier, _key_ring,
    _mount_fd, _password, _read, _strict_json, _secret_fingerprints, _sealed_ca_path,
)

MOUNT = Path("/run/secrets/batlokoa-customer")
MODE = "reviewed_existing_link_read_only"
ISSUER = "https://auth.ithute.co.ls"
AUDIENCE = "batlokoa-customers"
CALLBACK = PUBLIC + "/api/v1/auth/callback"
FILES = {
    "registration.json": 8192, "issuer-metadata.json": 16384,
    "approved-jwks.json": 65536, "loanhub-public.pem": 16384,
    "oidc-state-key": 44, "grant-keys.json": 8192, "exchange-key": 512,
    "database-password": 512, "database-ca.pem": 65536,
}
FIELDS = {
    "version", "mode", "company_id", "public_origin", "loanhub_origin",
    "issuer", "client_id", "registered_callback",
    "registered_by_operator", "issuer_metadata_reviewed",
    "proof_of_borrower_link_reviewed", "persistent_session_policy_reviewed",
    "existing_link_exchange_reviewed",
    "issuer_metadata_sha256", "approved_jwks_sha256", "loanhub_key_sha256",
    "expected_schema", "expected_role", "database_host", "database_port",
    "database_name", "database_ca_sha256",
}
METADATA_FIELDS = {
    "issuer", "authorization_endpoint", "token_endpoint", "jwks_uri",
    "id_token_signing_alg_values_supported", "response_types_supported",
    "grant_types_supported", "code_challenge_methods_supported",
    "token_endpoint_auth_methods_supported",
}
APPROVALS = {
    "registered_by_operator", "issuer_metadata_reviewed",
    "proof_of_borrower_link_reviewed", "persistent_session_policy_reviewed",
    "existing_link_exchange_reviewed",
}


def _reject():
    return ValueError("Invalid independent customer bootstrap configuration")


def _manifest(raw, company, env):
    _ambient(env)
    # Do not accidentally combine this separate assembly with the legacy
    # pilot (or its attendance/registration-write flags).
    if any(env.get(name) for name in (
        "BATLOKOA_EMPLOYEE_PILOT_MODE", "BATLOKOA_STAFF_SESSION_MODE",
        "BATLOKOA_ATTENDANCE_MODE", "BATLOKOA_LENDING_MODE",
        "BATLOKOA_EMPLOYEE_READONLY_DIRECTORY", "BATLOKOA_STAFF_NATIONAL_ID_CHECK",
    )):
        raise _reject()
    plan = _strict_json(raw, FIELDS)
    if (type(plan["version"]) is not int or plan["version"] != 1 or plan["mode"] != MODE
            or plan["company_id"] != str(company) or plan["public_origin"] != PUBLIC
            or plan["loanhub_origin"] != API or plan["issuer"] != ISSUER
            or plan["client_id"] != AUDIENCE or plan["registered_callback"] != CALLBACK
            or any(plan[name] is not True for name in APPROVALS)
            or not all(_digest(plan[name]) for name in (
                "issuer_metadata_sha256", "approved_jwks_sha256", "loanhub_key_sha256",
                "database_ca_sha256"))
            or not all(_identifier(plan[name]) for name in (
                "expected_schema", "expected_role", "database_name"))
            or plan["database_name"] in {"postgres", "template0", "template1"}
            or not _host(plan["database_host"])
            or type(plan["database_port"]) is not int or not 1 <= plan["database_port"] <= 65535):
        raise _reject()
    return plan


def _pinned_json(raw, digest, fields):
    if not compare_digest(sha256(raw).hexdigest(), digest):
        raise _reject()
    return _strict_json(raw, fields)


def _metadata_document(raw, digest):
    value = _pinned_json(raw, digest, METADATA_FIELDS)
    # This is a curated, reviewed subset of the discovery document, not
    # dynamic discovery. Require strictly typed, bounded advertised lists.
    for name in METADATA_FIELDS - {"issuer", "authorization_endpoint", "token_endpoint", "jwks_uri"}:
        field = value[name]
        if (type(field) is not list or not 1 <= len(field) <= 16
                or not all(type(item) is str and 1 <= len(item) <= 96 and item.isascii()
                           for item in field) or len(set(field)) != len(field)):
            raise _reject()
    if (value["issuer"] != ISSUER
            or not all(_reviewed_issuer_endpoint(ISSUER, value[name]) for name in (
                "authorization_endpoint", "token_endpoint", "jwks_uri"))
            or len({value["authorization_endpoint"], value["token_endpoint"], value["jwks_uri"]}) != 3
            or not all(expected in value[name] for name, expected in (
                ("id_token_signing_alg_values_supported", "RS256"),
                ("response_types_supported", "code"),
                ("grant_types_supported", "authorization_code"),
                ("code_challenge_methods_supported", "S256"),
                ("token_endpoint_auth_methods_supported", "none")))):
        raise _reject()
    return value


def _jwks_document(raw, digest):
    value = _pinned_json(raw, digest, {"keys"})
    rows = value["keys"]
    if type(rows) is not list or not 1 <= len(rows) <= 16:
        raise _reject()
    kids, material = set(), set()
    for row in rows:
        required = {"kty", "kid", "alg", "n", "e", "use"}
        if (type(row) is not dict or set(row) not in (required, required | {"key_ops"})
                or row["kty"] != "RSA" or row["alg"] != "RS256" or row["use"] != "sig"
                or ("key_ops" in row and row["key_ops"] != ["verify"])
                or type(row["kid"]) is not str or re.fullmatch(r"[A-Za-z0-9._-]{1,128}", row["kid"]) is None
                or not all(type(row[name]) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,2048}", row[name])
                           for name in ("n", "e"))):
            raise _reject()
        try:
            decoded = []
            for field in ("n", "e"):
                text = row[field]
                number = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
                if not number or number[0] == 0 or base64.urlsafe_b64encode(number).decode().rstrip("=") != text:
                    raise _reject()
                decoded.append(number)
        except (ValueError, binascii.Error):
            raise _reject() from None
        pair = tuple(decoded)
        if row["kid"] in kids or pair in material:
            raise _reject()
        kids.add(row["kid"])
        material.add(pair)
    return value


def _state_key(raw):
    try:
        material = base64.urlsafe_b64decode(raw)
        if len(material) != 32 or base64.urlsafe_b64encode(material) != raw:
            raise _reject()
    except (ValueError, binascii.Error):
        raise _reject() from None
    return material


def _public_key(raw, digest):
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
    if re.fullmatch(rb"\s*-----BEGIN PUBLIC KEY-----\s+[A-Za-z0-9+/=\r\n]+-----END PUBLIC KEY-----\s*", raw) is None:
        raise _reject()
    try:
        key = serialization.load_pem_public_key(raw)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise _reject() from None
    if (not isinstance(key, RSAPublicKey) or key.key_size < 2048
            or not compare_digest(sha256(key.public_bytes(serialization.Encoding.DER,
                serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest(), digest)):
        raise _reject()
    return key


def _tls_context(raw, digest):
    _ca(raw, digest)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # Do not load default system trust or client certificates. Only the
    # reviewed current CA is eligible for this private database hostname.
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization
        expected = {cert.public_bytes(serialization.Encoding.DER)
                    for cert in x509.load_pem_x509_certificates(raw)}
        context.load_verify_locations(cadata=raw.decode("ascii"))
        # Some runtime distributions preseed trust even on a new context.
        # Reject additional or missing trust rather than silently accepting it.
        if set(context.get_ca_certs(binary_form=True)) != expected:
            raise _reject()
    except (ValueError, ssl.SSLError):
        raise _reject() from None
    return context


class _PrivatePool:
    """One lifespan-owned asyncpg pool; startup does not open a socket."""

    def __init__(self, connect):
        self._connect = connect
        self._pool = None

    @asynccontextmanager
    async def lifespan(self):
        import asyncpg
        _ambient(os.environ)
        if self._pool is not None:
            raise _reject()
        pool = await asyncpg.create_pool(min_size=0, max_size=4, connect=self._connect)
        self._pool = pool
        try:
            yield
        finally:
            self._pool = None
            try:
                await asyncio.wait_for(pool.close(), timeout=5)
            except BaseException:
                pool.terminate()
                raise

    @asynccontextmanager
    async def acquire(self):
        pool = self._pool
        if pool is None:
            raise RuntimeError("Independent customer storage is not available")
        async with pool.acquire(timeout=5) as connection:
            yield connection


def _legacy_grant_denied(*args):
    """Only opaque existing-link issuance is eligible, never a JWT fallback."""
    return None


@dataclass(frozen=True, slots=True)
class CustomerBootstrap:
    auth: object
    public_key: object
    vault: object
    registration: object
    metadata: object
    signing_keys: object
    pool: _PrivatePool
    schema: str
    role: str
    _secret_ids: frozenset = field(repr=False, compare=False)


def _assemble(root, env):
    company = tenant(env)
    _ambient(env)
    from backend.app.approved_jwks import ApprovedJwksSnapshot
    from backend.app.oidc_discovery import parse_discovery
    from backend.app.staging_oidc import ApprovedStagingRegistration
    from backend.app.staging_auth_assembly import PinnedSigningKeys, build_staging_auth_assembly
    from .borrower_vault import PersistentBorrowerVault
    from .linked_grant import AUDIENCE as LINK_AUDIENCE, ISSUER as LINK_ISSUER, ExistingLinkedGrantService, approved_link_transport
    from dataclasses import replace

    if (ISSUER, AUDIENCE) != (LINK_ISSUER, LINK_AUDIENCE):
        raise _reject()
    with _mount_fd(root) as directory:
        def read(name):
            return _read(directory, name, limits=FILES)
        plan = _manifest(read("registration.json"), company, env)
        metadata = parse_discovery(_metadata_document(read("issuer-metadata.json"),
            plan["issuer_metadata_sha256"]), expected_issuer=ISSUER)
        snapshot = ApprovedJwksSnapshot(_jwks_document(read("approved-jwks.json"), plan["approved_jwks_sha256"]))
        public = _public_key(read("loanhub-public.pem"), plan["loanhub_key_sha256"])
        encryption = read("oidc-state-key")
        material = _state_key(encryption)
        active, keys = _key_ring(read("grant-keys.json"))
        if material in keys.values():
            raise _reject()
        password, exchange = _password(read("database-password")), _password(read("exchange-key"))
        if len(exchange) < 43 or password == exchange:
            raise _reject()
        _tls_context(read("database-ca.pem"), plan["database_ca_sha256"])

    schema, role = plan["expected_schema"], plan["expected_role"]
    host, port, db = plan["database_host"], plan["database_port"], plan["database_name"]
    digest = plan["database_ca_sha256"]
    settings = {"statement_timeout": "10000", "lock_timeout": "5000",
                "search_path": f"pg_catalog,{schema}", "application_name": "batlokoa-independent-customer"}

    def sync_connect():
        import psycopg
        try:
            _ambient(os.environ)
            with _mount_fd(root) as directory:
                raw = _read(directory, "database-ca.pem", limits=FILES)
            with _sealed_ca_path(raw, digest) as ca_path:
                return psycopg.connect(host=host, port=port, dbname=db, user=role, password=password,
                    sslmode="verify-full", sslrootcert=ca_path, sslcertmode="disable", gssencmode="disable",
                    connect_timeout=5, application_name=settings["application_name"],
                    options=f"-c statement_timeout=10000 -c lock_timeout=5000 -c search_path=pg_catalog,{schema}")
        except (OSError, ValueError, TypeError):
            raise psycopg.OperationalError("Independent customer storage configuration unavailable") from None

    async def async_connect(dsn=None, *, loop=None, connection_class=None, record_class=None):
        import asyncpg
        # Re-read trust on every physical connection, not every pool lease.
        # No DSN, caller host, environment transport or system CA fallback.
        try:
            if dsn is not None:
                raise _reject()
            _ambient(os.environ)
            with _mount_fd(root) as directory:
                context = _tls_context(_read(directory, "database-ca.pem", limits=FILES), digest)
            return await asyncpg.connect(host=host, port=port, database=db, user=role, password=password,
                ssl=context, timeout=5, command_timeout=10, server_settings=dict(settings),
                loop=loop, connection_class=connection_class or asyncpg.Connection,
                record_class=record_class or asyncpg.Record)
        except (OSError, ValueError, TypeError):
            raise RuntimeError("Independent customer storage configuration unavailable") from None

    pool = _PrivatePool(async_connect)
    registration = ApprovedStagingRegistration(ISSUER, AUDIENCE, PUBLIC, CALLBACK, company, True, True, True)
    signing = PinnedSigningKeys(metadata.jwks_uri, snapshot)
    assembly = build_staging_auth_assembly(registration=registration, discovered=metadata,
        signing_keys=signing, pool=pool, encryption_key=encryption, schema=schema)
    vault = PersistentBorrowerVault(sync_connect, company=company, issuer=ISSUER, keys=keys,
        active_key_id=active, verify_token_for=_legacy_grant_denied, schema=schema)
    linked = ExistingLinkedGrantService(company=company, vault=vault, keys=snapshot,
        exchange_key=exchange, transport_factory=approved_link_transport)
    auth = replace(assembly.auth, login=replace(assembly.auth.login, linked_grants=linked))
    from .gateway import check_public_binding
    check_public_binding(company, auth, public, vault, None, registration=registration,
                         issuer_metadata=metadata, signing_keys=signing)
    return CustomerBootstrap(auth, public, vault, registration, metadata, signing, pool, schema, role,
        _secret_fingerprints((password, exchange), (material, *keys.values())))


def _check_combined(customer, staff):
    """Both independently reviewed configurations must stay disjoint."""
    from cryptography.hazmat.primitives import serialization
    from .staff_bootstrap import StaffBootstrap
    if type(customer) is not CustomerBootstrap or type(staff) is not StaffBootstrap:
        raise _reject()
    if (customer.registration.batlokoa_tenant_id != staff.registration.company
            or customer.schema == staff.registration.expected_schema
            or customer.role == staff.registration.expected_role
            or not customer._secret_ids or not staff._secret_ids
            or customer._secret_ids & staff._secret_ids):
        raise _reject()
    # Both adapters explicitly pin the same LoanHub verification key. Never
    # compose two inconsistent reviews of the same origin and tenant.
    fingerprint = sha256(customer.public_key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
    if not compare_digest(fingerprint, staff.registration.loanhub_key_sha256):
        raise _reject()


async def _admit_storage(config, staff):
    """Explicit combined runtime startup gate; not operator/release approval.

    The exact configured pool and synchronous store factories are used.
    Only existing catalog/read-only pairing checks run; no provision, DDL,
    secret export, upstream provider or borrower-row read is attempted.
    """
    from .persistence_preflight import (
        inspect_persistence_schema, inspect_runtime_permissions, inspect_staff_runtime,
        inspect_storage_pair,
    )
    try:
        schema = await inspect_persistence_schema(config.pool, schema=config.schema)
        if schema.ready is not True:
            raise RuntimeError()
        rights = await inspect_runtime_permissions(config.pool, schema=config.schema,
                                                    expected_role=config.role)
        if rights.ready is not True:
            raise RuntimeError()
        paired = await inspect_storage_pair(config.pool, config.vault._connect,
                                            schema=config.schema,
                                            expected_async_role=config.role,
                                            expected_sync_role=config.role)
        if paired.ready is not True:
            raise RuntimeError()
        staff_rights = await asyncio.to_thread(
            inspect_staff_runtime, staff.sessions._connect,
            schema=staff.registration.expected_schema,
            expected_role=staff.registration.expected_role,
        )
        if staff_rights.ready is not True:
            raise RuntimeError()
    except Exception:
        # Do not expose schema names, endpoints, role details or underlying
        # connection diagnostics to the gateway logs or HTTP clients.
        raise RuntimeError("Independent storage admission failed") from None


def _gateway(config, staff=None, *, require_storage_admission=False):
    from .gateway import create_app as gateway_factory
    if require_storage_admission and staff is None:
        raise _reject()
    staff_args = {}
    if staff is not None:
        _check_combined(config, staff)
        staff_args = dict(staff_registration=staff.registration,
                          staff_public_key=staff.public_key, staff_sessions=staff.sessions)
    app = gateway_factory(auth=config.auth, public_key=config.public_key, session_token_for=config.vault,
        registration=config.registration, issuer_metadata=config.metadata, signing_keys=config.signing_keys,
        **staff_args)
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with config.pool.lifespan():
            if require_storage_admission:
                await _admit_storage(config, staff)
                import logging
                logging.getLogger("uvicorn.error").info(
                    "Independent read-only storage admission passed")
            async with previous(application) as state:
                yield state

    app.router.lifespan_context = lifespan
    return app


def create_app():
    """Explicit alternative customer-only entry point; default image unchanged."""
    return _gateway(_assemble(MOUNT, os.environ))


def create_combined_app():
    """Explicit alternative combined read-only entry point, never default."""
    from . import staff_bootstrap
    # Assemble and validate both before binding a single process-wide app.
    customer = _assemble(MOUNT, os.environ)
    staff = staff_bootstrap._assemble(staff_bootstrap.MOUNT, os.environ)
    return _gateway(customer, staff)



def create_admitted_combined_app():
    """Explicit candidate requiring real storage admission before serving.

    Import/assembly remain inert. Only an explicitly selected ASGI lifespan
    opens configured storage connections, and failure prevents startup. The
    default image and preflight-only alternative factories stay unchanged.
    """
    from . import staff_bootstrap
    customer = _assemble(MOUNT, os.environ)
    staff = staff_bootstrap._assemble(staff_bootstrap.MOUNT, os.environ)
    return _gateway(customer, staff, require_storage_admission=True)
