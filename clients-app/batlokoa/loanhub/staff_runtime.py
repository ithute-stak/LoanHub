"""Explicit independent read-only staff assembly, not a legacy attendance pilot.

No credentials, connection, migration, service request or activation by default.
The original attendance and pilot code remains intact and separate.
"""
from dataclasses import dataclass
from hashlib import sha256
import re
from uuid import UUID

from .gateway import API, PUBLIC


@dataclass(frozen=True, slots=True)
class ApprovedStaffRegistration:
    company: UUID
    public_origin: str
    loanhub_origin: str
    loanhub_key_sha256: str
    expected_schema: str
    expected_role: str
    staff_identity_reviewed: bool
    persistent_session_policy_reviewed: bool
    client_directory_reviewed: bool = False
    identity_review_reviewed: bool = False


def validate_independent_registration(company, registration, env):
    """Validate an explicitly reviewed plan; legacy activation flags cannot mix."""
    # Legacy persistent sessions are tied to an attendance profile, including
    # attendance write approval. Never require that approval for lending reads.
    legacy_flags = (
        "BATLOKOA_EMPLOYEE_PILOT_MODE", "BATLOKOA_STAFF_SESSION_MODE",
        "BATLOKOA_ATTENDANCE_MODE", "BATLOKOA_LENDING_MODE",
        "BATLOKOA_EMPLOYEE_READONLY_DIRECTORY", "BATLOKOA_STAFF_NATIONAL_ID_CHECK",
    )
    if any(env.get(name) for name in legacy_flags):
        raise ValueError("Independent staff configuration cannot mix legacy activation flags")
    if (type(registration) is not ApprovedStaffRegistration
            or type(company) is not UUID or not company.int
            or type(registration.company) is not UUID or registration.company != company
            or registration.public_origin != PUBLIC or registration.loanhub_origin != API
            or registration.staff_identity_reviewed is not True
            or registration.persistent_session_policy_reviewed is not True
            or type(registration.client_directory_reviewed) is not bool
            or type(registration.identity_review_reviewed) is not bool
            or not isinstance(registration.loanhub_key_sha256, str)
            or not re.fullmatch(r"[a-f0-9]{64}", registration.loanhub_key_sha256)
            or any(not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", name)
                   for name in (registration.expected_schema, registration.expected_role))):
        raise ValueError("Reviewed independent staff registration required")


def prepare_staff_config(company, registration, public_key, sessions, env):
    """Construct only the real verified staff adapter and durable store binding."""
    validate_independent_registration(company, registration, env)
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
    from backend.app.loanhub_staff_verifier import LoanHubStaffVerifier
    from backend.app.staff_login_routes import StaffLoginConfig
    from backend.app.staff_session_store import PostgresStaffSessionStore

    if (type(sessions) is not PostgresStaffSessionStore
            or not isinstance(public_key, RSAPublicKey) or public_key.key_size < 2048):
        raise ValueError("Persistent staff sessions and approved public verification key required")
    fingerprint = sha256(public_key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
    if fingerprint != registration.loanhub_key_sha256:
        raise ValueError("Staff verification key differs from reviewed key")
    # No injected HTTP client; the real verifier and routes use fixed origin,
    # TLS validation, no env proxy and no redirects. Lending staff always
    # require verified identity, not the old attendance-only membership path.
    verifier = LoanHubStaffVerifier(origin=API, public_key=public_key,
        batlokoa_company_id=company, company_lending=True)
    return StaffLoginConfig(PUBLIC, API, verifier, sessions)


def inspect_independent_staff_storage(company, registration, config, env):
    """Explicit isolated read-only review of the exact store's connection factory.

    This is not invoked by admission or startup and is not operational proof.
    """
    validate_independent_registration(company, registration, env)
    from backend.app.loanhub_staff_verifier import LoanHubStaffVerifier
    from backend.app.staff_login_routes import StaffLoginConfig
    from backend.app.staff_session_store import PostgresStaffSessionStore
    from .persistence_preflight import inspect_staff_runtime

    if (type(config) is not StaffLoginConfig
            or type(config.store) is not PostgresStaffSessionStore
            or type(config.verifier) is not LoanHubStaffVerifier
            or config.verifier._company_id != company
            or config.verifier._origin != API
            or config.verifier._allow_unverified_company_owner is not False
            or config.verifier._use_staff_context is not False
            or config.client is not None or config.verifier._client is not None
            or config.public_origin != PUBLIC or config.loanhub_origin != API):
        raise ValueError("Review requires the exact independent staff configuration")
    # Recheck the actual verifier's key against the reviewed fingerprint.
    prepare_staff_config(company, registration, config.verifier._public_key, config.store, env)
    return inspect_staff_runtime(config.store._connect,
        schema=registration.expected_schema, expected_role=registration.expected_role)


def attach_independent_staff(app, registration, config):
    """Install the reviewed, read-only staff adapters before serving requests."""
    state = app.state
    if (any(getattr(state, key, None) is not None for key in (
            "staff_login_config", "staff_client_directory", "staff_registration_identity_review"))
            or getattr(state, "lending_mode", "")
            or any(getattr(state, key, False) for key in (
                "staff_attendance_enabled", "staff_account_creation_enabled",
                "staff_client_directory_enabled", "staff_registration_identity_review_enabled"))):
        raise ValueError("Independent staff configuration cannot reuse another staff release")
    from backend.app.loanhub_staff_clients import LoanHubStaffClientDirectory
    from backend.app.loanhub_registration_review import LoanHubRegistrationReview

    # Construct optional adapters before changing state. Both remain separately
    # opt-in; identity review cannot authorize registration or create accounts.
    directory = LoanHubStaffClientDirectory(origin=API) if registration.client_directory_reviewed else None
    identity = LoanHubRegistrationReview(origin=API) if registration.identity_review_reviewed else None
    state.staff_login_config = config
    state.lending_mode = "read"
    if directory is not None:
        state.staff_client_directory = directory
        state.staff_client_directory_enabled = True
    if identity is not None:
        state.staff_registration_identity_review = identity
        state.staff_registration_identity_review_enabled = True
