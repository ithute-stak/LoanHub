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


def create_app(*, auth=None, public_key=None, session_token_for=None, payroll_review=None):
    """Keep all upstream login gates. Only trusted startup code may inject customer services."""
    company = tenant(os.environ)
    from backend.app.main import app
    return _bind(app, company, auth=auth, public_key=public_key, session_token_for=session_token_for,
                 payroll_review=payroll_review)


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
