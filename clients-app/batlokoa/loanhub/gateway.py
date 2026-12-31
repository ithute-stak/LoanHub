"""Independent Batlokoa ASGI entry point. No network or database work on import."""
import os
from secrets import compare_digest
from uuid import UUID

PUBLIC = "https://batlokoa.co.ls"
API = "https://api.loanhub.co.ls"


def staff_session_current(config, cookie, initial):
    """Re-resolve the same staff login before releasing a private read."""
    current = config.store.resolve(cookie)
    return (current is not None
            and current.logout_event_id == initial.logout_event_id
            and compare_digest(current.access_token, initial.access_token)
            and compare_digest(current.csrf_token, initial.csrf_token))


def verified_lending_staff(cfg, record):
    """Attendance membership alone cannot authorize private lending reads."""
    from backend.app.loanhub_staff_verifier import LoanHubStaffVerifier, StaffIdentityUnverified
    from backend.app.staff_authorization import StaffAccessDenied

    verifier = cfg.verifier
    if verifier._allow_unverified_company_owner:
        raise StaffIdentityUnverified()
    staff = verifier.verify(record.access_token)
    if verifier._use_staff_context:
        # The attendance staff-context endpoint verifies membership but does
        # not assert the staff user's identity verification status.
        identity = LoanHubStaffVerifier(origin=cfg.loanhub_origin,
            public_key=verifier._public_key, batlokoa_company_id=verifier._company_id,
            client=verifier._client, company_lending=True).verify(record.access_token)
        attributes = ("user_id", "company_id", "role", "active", "branch_ids", "company_wide_scope")
        if any(getattr(staff, key) != getattr(identity, key) for key in attributes):
            raise StaffAccessDenied("Inconsistent verified lending membership")
    return staff


def tenant(env):
    """Resolve the existing company only from trusted LoanHub configuration."""
    try:
        company = UUID(env["LOANHUB_BATLOKOA_COMPANY_ID"])
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise ValueError("Configure the verified existing Batlokoa company UUID") from exc
    if not company.int:
        raise ValueError("Empty tenant")
    for key in ("BATLOKOA_EMPLOYEE_COMPANY_ID", "BATLOKOA_ATTENDANCE_COMPANY_ID",
                "BORROWER_PORTAL_COMPANY_ID"):
        if key in env and env[key] != str(company):
            raise ValueError("Inconsistent tenant configuration")
    if env.get("BATLOKOA_EMPLOYEE_PILOT_MODE") and env.get("BATLOKOA_EMPLOYEE_COMPANY_ID") != str(company):
        raise ValueError("Staff tenant required")
    if env.get("BATLOKOA_LENDING_MODE", "") not in ("", "read"):
        raise ValueError("Only read-only lending is permitted")
    if env.get("BATLOKOA_OWNER_LOGIN_LOANHUB_ACTIVE_MEMBERSHIP", "false") != "false":
        raise ValueError("Unverified owner exception is disabled")
    if env.get("BATLOKOA_STAFF_CREATION_MODE"):
        raise ValueError("Staff creation is disabled")
    return company


def check_binding(company, staff, auth):
    if staff is not None and (staff.verifier._company_id != company or
                              staff.public_origin != PUBLIC or staff.loanhub_origin != API):
        raise ValueError("Staff configuration mismatch")
    if auth is not None and (auth.login.tenant_id != company or auth.public_origin != PUBLIC
                             or auth.login.redirect_uri != PUBLIC + "/api/v1/auth/callback"
                             or auth.sessions is None or auth.login.sessions is not auth.sessions):
        raise ValueError("Customer configuration mismatch")


def check_startup(state, company, auth):
    # Upstream exports a process-wide application. Never install a second
    # company's routes, session store or budget handler on a cached instance.
    if any(getattr(state, key, None) is not None for key in (
            "batlokoa_binding", "borrower_portal", "auth_route_config")):
        raise ValueError("Gateway already bound")
    staff = getattr(state, "staff_login_config", None)
    check_binding(company, staff, auth)
    mode = getattr(state, "lending_mode", "")
    if mode not in ("", "read") or (mode and staff is None):
        raise ValueError("Unsafe lending configuration")
    if getattr(state, "staff_account_creation_enabled", False):
        raise ValueError("Staff creation is disabled")
    return staff if mode == "read" else None


def _reviewed_issuer_endpoint(issuer, value):
    """Exact HTTPS issuer origin, canonical unencoded endpoint path; no URL discovery."""
    import re
    from urllib.parse import urlsplit

    if not isinstance(value, str) or not 1 <= len(value) <= 1024 or not value.isascii():
        return False
    try:
        parts = urlsplit(value)
        canonical = f"{parts.scheme}://{parts.netloc}{parts.path}"
        return (value == canonical and f"{parts.scheme}://{parts.netloc}" == issuer
                and re.fullmatch(r"/[A-Za-z0-9._~/-]+", parts.path) is not None
                and all(segment not in ("", ".", "..") for segment in parts.path.split("/")[1:]))
    except ValueError:
        return False


def check_public_binding(company, auth, public_key, session_token_for, payroll_review, *,
                         registration=None, issuer_metadata=None, signing_keys=None):
    """Reject accidental use of synthetic or nonpersistent adapters at startup.

    This is a configuration-only guard: it creates no connections, fetches no
    issuer keys and does not certify operational schema, role or secret policy.
    The isolated private review calls _bind directly for its test-only paths.
    """
    if payroll_review is not None:
        raise ValueError("Synthetic payroll review cannot be installed by the public factory")
    if auth is None:
        if any(x is not None for x in (public_key, session_token_for, registration,
                                       issuer_metadata, signing_keys)):
            raise ValueError("Partial customer configuration")
        return

    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
    from backend.app.auth_routes import AuthRouteConfig
    from backend.app.auth_verification import CentralAuthVerifier
    from backend.app.oidc_id_token import OidcIdTokenVerifier
    from backend.app.oidc_token_exchange import BackchannelCodeExchanger
    from backend.app.oidc_discovery import VerifiedOidcMetadata
    from backend.app.staging_oidc import ApprovedStagingRegistration, StagingNotReady, validate_staging_registration
    from backend.app.staging_auth_assembly import PinnedSigningKeys
    from backend.app.approved_jwks import ApprovedJwksSnapshot
    from backend.app.oidc_login import OidcLoginService
    from backend.app.oidc_transaction_store import PostgresOidcTransactionStore
    from backend.app.sessions import PostgresSessionStore
    from .borrower_vault import PersistentBorrowerVault
    from .linked_grant import ExistingLinkedGrantService, ISSUER, AUDIENCE, approved_link_transport

    if (type(auth) is not AuthRouteConfig or type(auth.login) is not OidcLoginService
            or type(auth.sessions) is not PostgresSessionStore
            or type(auth.login.transactions) is not PostgresOidcTransactionStore
            or type(auth.login.verifier) is not CentralAuthVerifier
            or type(auth.login.id_token_verifier) is not OidcIdTokenVerifier
            or type(auth.login.exchanger) is not BackchannelCodeExchanger
            or type(session_token_for) is not PersistentBorrowerVault
            or not isinstance(public_key, RSAPublicKey) or public_key.key_size < 2048):
        raise ValueError("Persistent existing-link customer configuration required")
    check_binding(company, None, auth)
    login, sessions, vault = auth.login, auth.sessions, session_token_for
    transactions = login.transactions
    linked = login.linked_grants
    if (login.provisioner is not None or type(linked) is not ExistingLinkedGrantService
            or linked.company != company or linked.vault is not vault
            or vault._company != company or vault._issuer != ISSUER
            or login.issuer != ISSUER or login.client_id != AUDIENCE
            or login.verifier.keys is not linked.keys
            or getattr(login.id_token_verifier, "keys", None) is not linked.keys):
        raise ValueError("Approved existing-link borrower binding required")
    # An independently reviewed provider registration/metadata must describe
    # the exact components being installed. A declared correct token endpoint
    # alone does not constrain a separately injected exchanger's actual URL.
    if (type(registration) is not ApprovedStagingRegistration
            or type(issuer_metadata) is not VerifiedOidcMetadata
            or type(signing_keys) is not PinnedSigningKeys
            or registration.registered_by_operator is not True
            or registration.issuer_metadata_reviewed is not True
            or registration.proof_of_borrower_link_reviewed is not True
            or type(issuer_metadata.token_endpoint_auth_methods_supported) is not tuple
            or not all(type(method) is str for method in
                       issuer_metadata.token_endpoint_auth_methods_supported)):
        raise ValueError("Operator-reviewed linked OIDC registration required")
    try:
        plan = validate_staging_registration(registration, issuer_metadata)
    except (StagingNotReady, ValueError, TypeError, AttributeError):
        raise ValueError("Unapproved OIDC registration") from None
    if (plan.issuer != ISSUER or plan.client_id != AUDIENCE or plan.tenant_id != company
            or plan.redirect_uri != login.redirect_uri or registration.public_origin != PUBLIC
            or plan.financial_access_enabled is not False
            or not all(_reviewed_issuer_endpoint(ISSUER, endpoint) for endpoint in
                       (plan.authorization_endpoint, plan.token_endpoint, plan.jwks_uri))
            or login.authorization_endpoint != plan.authorization_endpoint
            or login.token_endpoint != plan.token_endpoint
            or signing_keys.jwks_uri != plan.jwks_uri
            or type(signing_keys.source) is not ApprovedJwksSnapshot
            or signing_keys.source is not linked.keys
            or not 1 <= len(signing_keys.source._approved) <= 16
            or not all(isinstance(key, RSAPublicKey) and key.key_size >= 2048
                       for key in signing_keys.source._approved.values())):
        raise ValueError("Reviewed OIDC provider or signing-key binding mismatch")
    if (login.verifier.issuer != plan.issuer or login.verifier.audience != plan.client_id
            or login.id_token_verifier.issuer != plan.issuer
            or login.id_token_verifier.client_id != plan.client_id
            or login.exchanger.token_endpoint != plan.token_endpoint
            or login.exchanger.client_id != plan.client_id
            or login.exchanger.expected_redirect_uri != plan.redirect_uri
            or login.exchanger.transport is not None
            or linked._transport_factory is not approved_link_transport):
        raise ValueError("Unreviewed OIDC verifier or backchannel adapter")
    # The reviewed persistent login model uses the same async pool and schema
    # for single-use login state and customer sessions. The synchronous grant
    # factory remains separately managed; matching table identifiers here
    # does NOT establish that its DSN/login actually resolves to that database.
    prefix = sessions._sessions.rpartition(".")[0]
    if (transactions._pool is not sessions._pool
            or transactions._table != prefix + ".oidc_login_transactions"
            or sessions._sessions != prefix + ".customer_sessions"
            or sessions._links != prefix + ".customer_account_links"
            or sessions._revocations != prefix + ".customer_central_session_revocations"
            or vault._sessions != sessions._sessions or vault._links != sessions._links
            or vault._revocations != sessions._revocations
            or vault._grants != prefix + ".customer_grants"):
        raise ValueError("Persistent customer storage binding mismatch")


def create_app(*, auth=None, public_key=None, session_token_for=None, payroll_review=None,
               registration=None, issuer_metadata=None, signing_keys=None,
               staff_registration=None, staff_public_key=None, staff_sessions=None):
    """Keep upstream login gates; refuse review-only paths in the public factory."""
    company = tenant(os.environ)
    check_public_binding(company, auth, public_key, session_token_for, payroll_review,
                         registration=registration, issuer_metadata=issuer_metadata,
                         signing_keys=signing_keys)
    staff_config = None
    if any(value is not None for value in (staff_registration, staff_public_key, staff_sessions)):
        from .staff_runtime import prepare_staff_config
        staff_config = prepare_staff_config(company, staff_registration,
            staff_public_key, staff_sessions, os.environ)
    from backend.app.main import app
    if staff_config is not None:
        from .staff_runtime import attach_independent_staff
        check_startup(app.state, company, auth)
        attach_independent_staff(app, staff_registration, staff_config)
    return _bind(app, company, auth=auth, public_key=public_key, session_token_for=session_token_for)


def _bind(app, company, *, auth=None, public_key=None, session_token_for=None, payroll_review=None):
    """Attach the reviewed adapters before the first request."""
    lending_staff = check_startup(app.state, company, auth)
    if payroll_review is not None:
        from .payroll_review import PayrollReviewService
        if (type(payroll_review) is not PayrollReviewService or payroll_review.company != company
                or lending_staff is None):
            raise ValueError("Synthetic payroll review requires verified read-only staff mode")
    if auth is not None:
        from backend.app.auth_routes import AuthRouteConfig
        from backend.app.borrower_portal import configure_portal
        if not isinstance(auth, AuthRouteConfig) or public_key is None or not callable(session_token_for):
            raise ValueError("Verified customer login, public key and session-bound vault required")
        # Activation can create account links and issue a separate grant
        # which the upstream portal resolves instead of our guarded vault.
        if auth.login.provisioner is not None:
            raise ValueError("Activation is disabled")
        linked = auth.login.linked_grants
        if linked is not None:
            from loanhub.linked_grant import ExistingLinkedGrantService, ISSUER, AUDIENCE
            if (type(linked) is not ExistingLinkedGrantService or
                    linked.company != company or linked.vault is not session_token_for
                    or auth.login.issuer != ISSUER or auth.login.client_id != AUDIENCE
                    or auth.login.verifier.keys is not linked.keys
                    or getattr(auth.login.id_token_verifier, "keys", None) is not linked.keys):
                raise ValueError("Existing-link grant binding mismatch")
        # Agreement delivery writes a LoanHub audit row; leave it disabled too.
        configure_portal(app, auth=auth, company=company, origin=API,
                         public_key=public_key, session_token_for=session_token_for, applications=False, signing=False,
                         document_review=False, linked_grants=linked)
    if lending_staff is not None:
        from .budget import install
        install(app, lending_staff, company, review=payroll_review)
        if payroll_review is not None:
            from .payroll_review import install as install_payroll
            install_payroll(app, lending_staff, company, payroll_review)
    app.state.batlokoa_binding = company
    return app
