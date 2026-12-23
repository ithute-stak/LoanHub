"""Dedicated customer grants. These opaque credentials never authenticate general APIs."""
import hashlib
import os
import re
import secrets
import time
from functools import lru_cache
from uuid import UUID

import jwt
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.access_control import (COMPANY_MANAGEMENT_ROLES, TenantContext, assert_branch_scope,
                                 get_user_context, require_tenant_roles)
from database.models.borrower import Borrower
from database.models.company import LoanCompany
from database.models.company_client import CompanyBorrowerAccount as Account
from database.models.enums import CompanyStatus, UserRole
from database.models.origination import BorrowerKYCProfile, OriginationPolicy
from database.models.user import User
from database.session import get_db

router = APIRouter()
ISSUER = "https://auth.ithute.co.ls"
AUDIENCE = "batlokoa-customers"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def require(ok):
    if not ok:
        raise HTTPException(403, "Portal access unavailable", headers={"Cache-Control": "no-store"})


def settings():
    key = os.getenv("BORROWER_PORTAL_EXCHANGE_KEY", "")
    company = os.getenv("BORROWER_PORTAL_COMPANY_ID")
    require(len(key) >= 43 and company and company == os.getenv("BORROWER_ACTIVATION_COMPANY_ID"))
    return UUID(company), key


def phone(value):
    match = re.fullmatch(r"(?:[+]?266)?([0-9]{8})", str(value).strip())
    require(match)
    return match[1]


def eligible(db, account, company):
    from routers.company_clients import _kyc_snapshot
    require(account and account.company_id == company and account.status == "active" and account.branch_id)
    lender = db.get(LoanCompany, company)
    require(lender and lender.is_active and lender.status == CompanyStatus.APPROVED)
    require(db.query(OriginationPolicy).filter_by(company_id=company, currency="LSL", is_active=True).first())
    profile = db.query(BorrowerKYCProfile).filter_by(borrower_id=account.borrower_id).one_or_none()
    require(profile and profile.company_id == company and _kyc_snapshot(account, profile)["status"] == "verified"
            and profile.reviewed_at and profile.reviewed_by_user_id and profile.identity_verified
            and profile.phone_verified and profile.address_verified and not profile.sanctions_hit
            and not profile.fraud_flag and not profile.politically_exposed and not profile.adverse_media_hit)
    user = db.get(User, db.get(Borrower, account.borrower_id).user_id)
    require(user and user.role == UserRole.BORROWER and user.is_active)
    return user


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_reference: str = Field(min_length=1, max_length=120)


@router.post("/company/accounts/{account_id}/activation/{action}")
def manage(account_id: UUID, action: str, body: Confirmation, response: Response,
           context: TenantContext = Depends(get_user_context), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    company, _ = settings()
    require_tenant_roles(context, COMPANY_MANAGEMENT_ROLES | {UserRole.BRANCH_MANAGER})
    require(context.company_id == company and action in ("issue", "revoke"))
    account = db.query(Account).filter_by(id=account_id, company_id=company).with_for_update().one_or_none()
    require(account and account.account_reference == body.account_reference)
    assert_branch_scope(context, account.branch_id)
    params = dict(account=account_id, company=company, borrower=account.borrower_id, actor=context.user.id)
    if action == "revoke":
        require(db.execute(text("""UPDATE borrower_portal_links SET revoked_at=now(), revoked_by=:actor,
            code_hash=NULL WHERE account_id=:account AND revoked_at IS NULL"""), params).rowcount == 1)
        db.commit()
        return {"status": "revoked"}
    user = eligible(db, account, company)
    require(user.id != context.user.id)
    code = secrets.token_hex(16)
    require(db.execute(text("""INSERT INTO borrower_portal_links
        (account_id, company_id, borrower_id, user_id, issued_by, code_hash)
        VALUES (:account,:company,:borrower,:uid,:actor,:hash)
        ON CONFLICT (account_id) DO UPDATE SET issued_by=:actor, issued_at=now(), code_hash=:hash
        WHERE borrower_portal_links.subject IS NULL AND borrower_portal_links.revoked_at IS NULL
        AND borrower_portal_links.user_id=:uid AND borrower_portal_links.borrower_id=:borrower"""),
        dict(params, uid=user.id, hash=digest(code))).rowcount == 1)
    db.commit()
    return {"activation_code": code, "expires_in": 600}


@lru_cache(maxsize=1)
def signing_keys():
    return jwt.PyJWKClient(ISSUER + "/.well-known/jwks.json", timeout=5)


def identity(token):
    try:
        claims = jwt.decode(token, signing_keys().get_signing_key_from_jwt(token).key,
                            algorithms=["RS256"], issuer=ISSUER, audience=AUDIENCE,
                            options={"require": ["iat","exp","sub","sid","nonce"], "strict_aud": True})
        require(claims.get("token_use") == "id" and claims.get("phone_number_verified") is True)
        return UUID(claims["sub"]), UUID(claims["sid"]), phone(claims.get("phone_number")), int(claims["exp"])
    except Exception:
        raise HTTPException(403, "Identity unavailable") from None


def bound_user(db, row, company):
    require(row and row.company_id == company and not row.revoked_at)
    account = db.get(Account, row.account_id)
    user = eligible(db, account, company)
    require(account.borrower_id == row.borrower_id and user.id == row.user_id
            and (not user.auth_user_id or user.auth_user_id == row.subject))
    return account, user


@router.post("/exchange")
def exchange(response: Response, db: Session = Depends(get_db),
             x_portal_key: str = Header(""), x_identity: str = Header(""),
             x_activation: str = Header("")):
    response.headers["Cache-Control"] = "no-store"
    company, key = settings()
    require(secrets.compare_digest(key.encode(), x_portal_key.encode()) and 1 <= len(x_identity) <= 8192)
    subject, sid, number, expiry = identity(x_identity)
    ttl = min(900, expiry - int(time.time()))
    require(ttl > 5)
    if x_activation:
        require(re.fullmatch("[0-9a-f]{32}", x_activation))
        row = db.execute(text("""SELECT * FROM borrower_portal_links WHERE code_hash=:hash
            AND subject IS NULL AND issued_at > now()-interval '10 minutes' FOR UPDATE"""),
            dict(hash=digest(x_activation))).first()
    else:
        row = db.execute(text("SELECT * FROM borrower_portal_links WHERE subject=:sub FOR UPDATE"),
                         dict(sub=subject)).first()
    require(row and row.company_id == company and not row.revoked_at)
    account = db.get(Account, row.account_id)
    user = eligible(db, account, company)
    require(account.borrower_id == row.borrower_id and user.id == row.user_id and phone(user.phone) == number
            and (not user.auth_user_id or user.auth_user_id == subject)
            and not db.query(User).filter(User.auth_user_id == subject, User.id != user.id).first())
    params = dict(account=account.id, sub=subject, sid=sid)
    token = "bp1_" + secrets.token_urlsafe(32)
    try:
        if x_activation:
            db.execute(text("""UPDATE borrower_portal_links SET subject=:sub, linked_at=now(),
                code_hash=NULL WHERE account_id=:account"""), params)
        db.execute(text("UPDATE borrower_portal_grants SET revoked_at=now() WHERE account_id=:account AND revoked_at IS NULL"), params)
        db.execute(text("""INSERT INTO borrower_portal_grants(digest,account_id,sid,expires_at)
            VALUES (:hash,:account,:sid,to_timestamp(:expires))"""),
            dict(params, hash=digest(token), expires=int(time.time())+ttl))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(403, "Identity unavailable") from None
    return dict(company_id=company, borrower_id=row.borrower_id, subject=subject, sid=sid,
                token=token, expires_in=ttl)


def grant_member(db, token):
    company, _ = settings()
    row = db.execute(text("""SELECT l.* FROM borrower_portal_links l JOIN borrower_portal_grants g
        ON g.account_id=l.account_id WHERE g.digest=:hash AND g.revoked_at IS NULL
        AND g.expires_at>now() AND l.subject IS NOT NULL FOR SHARE OF g,l"""),
        dict(hash=digest(token))).first()
    account, user = bound_user(db, row, company)
    return account, user.id


def ipay_proof(encoded):
    """Dedicated read-only audience. Never accept portal grants or a borrower ID."""
    import json
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        public = bytes.fromhex(os.environ["IPAY_LINK_PUBLIC_KEY_HEX"])
        allowed = json.loads(os.environ["IPAY_LINK_COMPANIES"])
        claims = jwt.decode(encoded, Ed25519PublicKey.from_public_bytes(public),
                            algorithms=["EdDSA"], issuer="ipay-customer-cards",
                            audience="loanhub:verified-link",
                            options={"require": ["sub", "company", "source", "iat", "exp", "jti"],
                                     "strict_aud": True})
        source = claims["source"]
        company, subject, challenge = (UUID(claims[k]) for k in ("company", "sub", "jti"))
        require(all(v.int for v in (company, subject, challenge)) and source in ("loanhub", "batlokoa")
                and allowed[str(company)] == source
                and type(claims["iat"]) is int and type(claims["exp"]) is int
                and 0 < claims["exp"] - claims["iat"] <= 30)
        if source == "batlokoa":
            require(str(company) == os.environ["BORROWER_ACTIVATION_COMPANY_ID"]
                    == os.environ["BORROWER_PORTAL_COMPANY_ID"])
        return source, company, subject, challenge
    except Exception:
        require(False)


@router.post("/ipay/verified-link")
def ipay_link(response: Response, x_ipay_proof: str = Header(""), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    require(1 <= len(x_ipay_proof) <= 2048)
    source, company, subject, challenge = ipay_proof(x_ipay_proof)
    # Batlokoa requires the existing branch-approved, phone-verified activation.
    # A pending or revoked activation must never fall through to global identity.
    if source == "batlokoa":
        row = db.execute(text("""SELECT * FROM borrower_portal_links WHERE company_id=:company
            AND subject=:subject AND linked_at IS NOT NULL AND code_hash IS NULL
            AND revoked_at IS NULL FOR SHARE"""), dict(company=company, subject=subject)).one_or_none()
        account, user = bound_user(db, row, company)
        require(not db.query(User).filter(User.auth_user_id == subject, User.id != user.id).first())
    else:
        user = db.query(User).filter_by(auth_user_id=subject).one_or_none()
        require(user and user.is_verified and user.is_active and user.must_change_password is False)
        accounts = (db.query(Account).join(Borrower, Borrower.id == Account.borrower_id)
                    .filter(Account.company_id == company, Borrower.user_id == user.id,
                            Account.status == "active").limit(2).all())
        require(len(accounts) == 1)
        account = accounts[0]
        require(eligible(db, account, company).id == user.id)
        prior = db.execute(text("""SELECT subject, revoked_at, linked_at FROM borrower_portal_links
            WHERE account_id=:account"""), dict(account=account.id)).one_or_none()
        require(not prior or (prior.subject == subject and prior.linked_at and not prior.revoked_at))
    return dict(source=source, company=str(company), subject=str(subject), challenge=str(challenge),
                account=str(account.id), borrower=str(account.borrower_id))
