"""Opt-in independent staff factory with an operator-reviewed private mount.

The normal gateway command does not import or invoke this factory. No database
connection, migration, key provisioning, external request or attendance
release occurs when this module is imported or the configuration is assembled.
"""
import base64
import binascii
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
import stat
from uuid import UUID

from .gateway import tenant
from .staff_runtime import ApprovedStaffRegistration, validate_independent_registration

MOUNT = Path("/run/secrets/batlokoa-staff")
MODE = "reviewed_independent_read_only"
FILES = {
    "registration.json": 8192,
    "loanhub-public.pem": 16384,
    "session-keys.json": 8192,
    "database-password": 1024,
    "database-ca.pem": 65536,
}
FIELDS = {
    "version", "mode", "company_id", "public_origin", "loanhub_origin",
    "loanhub_key_sha256", "expected_schema", "expected_role",
    "staff_identity_reviewed", "persistent_session_policy_reviewed",
    "client_directory_reviewed", "identity_review_reviewed",
    "database_host", "database_port", "database_name", "database_ca_sha256",
}


def _reject():
    return ValueError("Invalid independent staff bootstrap configuration")


def _ambient(env):
    # libpq understands a wide range of environment defaults, including
    # addresses, service files and TLS settings. Do not permit silent overrides.
    if any(key.startswith("PG") for key in env):
        raise _reject()


@contextmanager
def _mount_fd(root):
    fd = None
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        info = os.fstat(fd)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in {0, os.geteuid()}
                or info.st_mode & 0o077):
            raise _reject()
        yield fd
    except OSError:
        raise _reject() from None
    finally:
        if fd is not None:
            os.close(fd)


@contextmanager
def _file_fd(directory, name, *, limits=FILES):
    fd = None
    try:
        cap = limits[name]
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     dir_fd=directory)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in {0, os.geteuid()}
                or info.st_mode & 0o077 or info.st_nlink != 1
                or not 1 <= info.st_size <= cap):
            raise _reject()
        chunks, size = [], 0
        while size <= cap:
            part = os.read(fd, min(8192, cap + 1 - size))
            if not part:
                break
            chunks.append(part)
            size += len(part)
        after = os.fstat(fd)
        if size != info.st_size or size > cap or after.st_size != size or after.st_mtime_ns != info.st_mtime_ns:
            raise _reject()
        os.lseek(fd, 0, os.SEEK_SET)
        yield fd, b"".join(chunks)
    except (OSError, KeyError):
        raise _reject() from None
    finally:
        if fd is not None:
            os.close(fd)


def _read(directory, name, *, limits=FILES):
    with _file_fd(directory, name, limits=limits) as (_, value):
        return value


def _strict_json(raw, fields):
    def pairs(rows):
        result = {}
        for name, value in rows:
            if name in result:
                raise _reject()
            result[name] = value
        return result

    def constant(_):
        raise _reject()

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant)
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise _reject() from None
    if type(value) is not dict or set(value) != fields:
        raise _reject()
    return value


def _identifier(value):
    return (type(value) is str and re.fullmatch(r"[a-z][a-z0-9_]{0,62}", value)
            and not value.startswith("pg_") and value != "information_schema")


def _host(value):
    return (type(value) is str and 1 <= len(value) <= 253
            and value != "localhost"
            and any(c.isalpha() for c in value)
            and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                    for label in value.split(".")))


def _digest(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _manifest(raw, company, env):
    value = _strict_json(raw, FIELDS)
    try:
        identifier = UUID(value["company_id"])
    except (ValueError, TypeError, AttributeError):
        raise _reject() from None
    if (type(value["version"]) is not int or value["version"] != 1 or value["mode"] != MODE
            or str(identifier) != value["company_id"]
            or not _identifier(value["expected_schema"]) or not _identifier(value["expected_role"])
            or not _identifier(value["database_name"])
            or value["database_name"] in {"postgres", "template0", "template1"}
            or not _host(value["database_host"])
            or type(value["database_port"]) is not int or not 1 <= value["database_port"] <= 65535
            or not _digest(value["database_ca_sha256"])):
        raise _reject()
    plan = ApprovedStaffRegistration(
        identifier, value["public_origin"], value["loanhub_origin"],
        value["loanhub_key_sha256"], value["expected_schema"], value["expected_role"],
        value["staff_identity_reviewed"], value["persistent_session_policy_reviewed"],
        value["client_directory_reviewed"], value["identity_review_reviewed"])
    validate_independent_registration(company, plan, env)
    return plan, value["database_host"], value["database_port"], value["database_name"], value["database_ca_sha256"]


def _key_ring(raw):
    value = _strict_json(raw, {"active_key_id", "keys"})
    keys, active = value["keys"], value["active_key_id"]
    if (type(keys) is not dict or not 1 <= len(keys) <= 16
            or type(active) is not str or active not in keys):
        raise _reject()
    decoded = {}
    try:
        for name, key in keys.items():
            if (not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name)
                    or type(key) is not str or len(key) != 44):
                raise _reject()
            material = base64.b64decode(key, validate=True)
            if len(material) != 32 or base64.b64encode(material).decode("ascii") != key:
                raise _reject()
            decoded[name] = material
        if len(set(decoded.values())) != len(decoded):
            raise _reject()
    except (ValueError, TypeError, binascii.Error):
        raise _reject() from None
    return active, decoded


def _password(raw):
    # Operator supplies a distinct generated secret as an opaque literal,
    # never a connection string or directive. No ambiguous whitespace.
    if not 32 <= len(raw) <= 512 or any(char < 33 or char > 126 for char in raw):
        raise _reject()
    return raw.decode("ascii")


def _ca(raw, fingerprint):
    from cryptography import x509
    if (not compare_digest(sha256(raw).hexdigest(), fingerprint)
            or re.fullmatch(rb"(?:\s*-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----\s*)+", raw) is None):
        raise _reject()
    try:
        certs = x509.load_pem_x509_certificates(raw)
        now = datetime.now(timezone.utc)
        if not 1 <= len(certs) <= 8 or any(
                not cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
                or not cert.not_valid_before_utc <= now < cert.not_valid_after_utc for cert in certs):
            raise _reject()
    except (ValueError, x509.ExtensionNotFound):
        raise _reject() from None


@contextmanager
def _sealed_ca_path(raw, fingerprint):
    """Linux-only immutable, in-memory snapshot for the actual libpq handshake.

    The reviewed mount is still reopened and checked for every connection.
    Do not pass its mutable inode to libpq after hashing: a same-owner
    replacement or in-place edit during connection must not change trust.
    No temporary file or unsealed fallback is allowed.
    """
    _ca(raw, fingerprint)
    fd = None
    try:
        import fcntl
        fd = os.memfd_create("batlokoa-approved-ca", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
        os.fchmod(fd, 0o400)
        remaining = memoryview(raw)
        while remaining:
            count = os.write(fd, remaining)
            if count <= 0:
                raise _reject()
            remaining = remaining[count:]
        os.lseek(fd, 0, os.SEEK_SET)
        required = (fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, required)
        if fcntl.fcntl(fd, fcntl.F_GET_SEALS) & required != required:
            raise _reject()
        path = f"/proc/self/fd/{fd}"
        if not os.path.samestat(os.fstat(fd), os.stat(path)):
            raise _reject()
        yield path
    except (OSError, AttributeError, ImportError):
        raise _reject() from None
    finally:
        if fd is not None:
            os.close(fd)


def _secret_fingerprints(literals, key_material):
    """Ephemeral equality checks only; never log or persist the digests."""
    raw = [value.encode("ascii") for value in literals]
    for value in key_material:
        raw.extend((value, base64.b64encode(value), base64.b64encode(value).rstrip(b"="),
                    base64.urlsafe_b64encode(value), base64.urlsafe_b64encode(value).rstrip(b"=")))
    return frozenset(sha256(value).digest() for value in raw)


@dataclass(frozen=True, slots=True)
class StaffBootstrap:
    registration: ApprovedStaffRegistration
    public_key: object
    sessions: object
    _secret_ids: frozenset = field(repr=False, compare=False)


def _assemble(root, env):
    """Private configurable-root helper for synthetic tests; no connection made."""
    _ambient(env)
    company = tenant(env)
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
    from backend.app.staff_session_store import PostgresStaffSessionStore
    from .staff_runtime import prepare_staff_config
    with _mount_fd(root) as directory:
        plan, host, port, database, ca_hash = _manifest(_read(directory, "registration.json"), company, env)
        pem = _read(directory, "loanhub-public.pem")
        if re.fullmatch(rb"\s*-----BEGIN PUBLIC KEY-----\s+[A-Za-z0-9+/=\r\n]+-----END PUBLIC KEY-----\s*", pem) is None:
            raise _reject()
        try:
            public = serialization.load_pem_public_key(pem)
        except (ValueError, TypeError, UnsupportedAlgorithm):
            raise _reject() from None
        if not isinstance(public, RSAPublicKey):
            raise _reject()
        active, keys = _key_ring(_read(directory, "session-keys.json"))
        password = _password(_read(directory, "database-password"))
        _ca(_read(directory, "database-ca.pem"), ca_hash)

    def connect():
        import psycopg
        # Recheck actual ambient defaults and pin the exact CA file descriptor
        # through the synchronous libpq TLS handshake. No caller-controlled DSN,
        # hostaddr, service, options or certificates are accepted.
        try:
            _ambient(os.environ)
            with _mount_fd(root) as directory:
                raw = _read(directory, "database-ca.pem")
            with _sealed_ca_path(raw, ca_hash) as ca_path:
                return psycopg.connect(
                    host=host, port=port, dbname=database, user=plan.expected_role, password=password,
                    sslmode="verify-full", sslrootcert=ca_path, gssencmode="disable",
                    sslcertmode="disable", connect_timeout=5, application_name="batlokoa-independent-staff",
                    options=f"-c statement_timeout=10000 -c lock_timeout=5000 -c search_path=pg_catalog,{plan.expected_schema}")
        except (ValueError, OSError, TypeError):
            raise psycopg.OperationalError("Independent staff storage configuration unavailable") from None

    sessions = PostgresStaffSessionStore(connect, keys=keys, active_key_id=active)
    # Check the exact key fingerprint and store type using the original reviewed
    # independent admission function, without contacting the database or LoanHub.
    prepare_staff_config(company, plan, public, sessions, env)
    return StaffBootstrap(plan, public, sessions, _secret_fingerprints((password,), keys.values()))


def create_app():
    """Explicit alternative factory only; never the default image command."""
    from .gateway import create_app as gateway_factory
    config = _assemble(MOUNT, os.environ)
    return gateway_factory(staff_registration=config.registration,
                           staff_public_key=config.public_key, staff_sessions=config.sessions)
