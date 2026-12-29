"""Independent Batlokoa ASGI entry point. No network or database work on import."""
import os
from uuid import UUID

PUBLIC = "https://batlokoa.co.ls"
API = "https://api.loanhub.co.ls"


def tenant(env):
    """Resolve the existing company only from trusted LoanHub configuration."""
    try:
        company = UUID(env["LOANHUB_BATLOKOA_COMPANY_ID"])
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise ValueError("Configure the verified existing Batlokoa company UUID") from exc
    if not company.int:
        raise ValueError("Empty tenant")
    for key in ("BATLOKOA_EMPLOYEE_COMPANY_ID", "BATLOKOA_ATTENDANCE_COMPANY_ID"):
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
    if auth is not None and (auth.login.tenant_id != company or auth.public_origin != PUBLIC):
        raise ValueError("Customer configuration mismatch")


def create_app(*, auth=None, public_key=None, token_for=None):
    """Keep all upstream login gates. Only trusted startup code may inject customer services."""
    company = tenant(os.environ)
    from backend.app.main import app
    staff = getattr(app.state, "staff_login_config", None)
    check_binding(company, staff, auth)
    if getattr(app.state, "lending_mode", "") not in ("", "read"):
        raise ValueError("Unsafe lending mode")
    if staff is not None and getattr(app.state, "lending_mode", "") == "read":
        from .budget import install
        install(app, staff, company)
    if getattr(app.state, "borrower_portal", None) is not None:
        raise ValueError("Customer portal already bound")
    if auth is not None:
        from backend.app.auth_routes import AuthRouteConfig
        from backend.app.borrower_portal import configure_portal
        if not isinstance(auth, AuthRouteConfig) or public_key is None or not callable(token_for):
            raise ValueError("Verified customer login, public key and vault required")
        configure_portal(app, auth=auth, company=company, origin=API,
                         public_key=public_key, token_for=token_for, applications=False, signing=False)
    return app
