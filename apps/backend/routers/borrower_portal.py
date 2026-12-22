"""Single-lender borrower self-service. No offer, approval or payment authority."""
import base64
import calendar
import hashlib
import time
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy.orm import Session, selectinload

from core.security import get_current_local_user, oauth2_scheme
from core.access_control import (
    COMPANY_MANAGEMENT_ROLES, TenantContext, assert_branch_scope,
    get_user_context, require_tenant_roles,
)
from database.models.audit_log import AuditLog
from database.models.person import Person
from database.models.file_management import ManagedFile
from database.models.borrower import Borrower
from database.models.client_loan_company import ClientCompanyLoan as Loan
from database.models.company import LoanCompany
from database.models.company_client import CompanyBorrowerAccount as Account
from database.models.enums import CompanyStatus, LoanStatus, UserRole
from database.models.loan_product import LoanProduct
from database.models.origination import OriginationPolicy, LoanContract
from database.models.professional_lending import DirectLoanApplication as Application
from database.session import get_db
from services.origination_service import enforce_duplicate_policy
from utils.decode_encode_token import decode_token

from routers import borrower_activation

router = APIRouter(prefix="/borrower-portal", tags=["Borrower self-service"])


router.include_router(borrower_activation.router)


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: UUID
    borrower_id: UUID
    company_id: UUID
    product_id: UUID
    amount_minor: StrictInt = Field(gt=0, le=999999999999)
    months: StrictInt = Field(ge=1, le=120)
    first_due: date
    purpose: str = Field(min_length=3, max_length=500)


def dates(first, months):
    result = []
    for i in range(months):
        year, month = divmod(first.month - 1 + i, 12)
        year += first.year
        month += 1
        day = min(first.day, calendar.monthrange(year, month)[1])
        result.append(date(year, month, day).isoformat())
    return result


def member(response: Response, db: Session = Depends(get_db),
           token=Depends(oauth2_scheme)):
    response.headers["Cache-Control"] = "no-store"
    if token.startswith("bp1_"):
        return borrower_activation.grant_member(db, token)
    user = get_current_local_user(token, db)
    try:
        company = UUID(os.environ["BORROWER_PORTAL_COMPANY_ID"])
    except (KeyError, ValueError):
        raise HTTPException(503, "Portal unavailable")
    claims = decode_token(token)
    if (claims.get("token_type") != "access" or not isinstance(claims.get("session_jti"), str)
            or not claims["session_jti"] or "impersonated_by" in claims
            or str(claims.get("user_id")) != str(user.id) or user.role != UserRole.BORROWER
            or user.is_active is not True or user.is_verified is not True
            or user.must_change_password is not False):
        raise HTTPException(403, "Verified borrower required")
    account = (db.query(Account).join(Borrower, Borrower.id == Account.borrower_id)
               .join(LoanCompany, LoanCompany.id == Account.company_id)
               .filter(Borrower.user_id == user.id, Account.company_id == company,
                       Account.status == "active", LoanCompany.is_active.is_(True),
                       LoanCompany.status == CompanyStatus.APPROVED).one_or_none())
    if not db.query(OriginationPolicy).filter(OriginationPolicy.company_id == company,
                                              OriginationPolicy.currency == "LSL",
                                              OriginationPolicy.is_active.is_(True)).first():
        raise HTTPException(503, "Portal unavailable")
    if not account:
        raise HTTPException(403, "Active client required")
    return account, user.id


def product(db, company):
    if not os.getenv("BORROWER_PORTAL_PRODUCT_ID"):
        return None
    return db.query(LoanProduct).filter(
        LoanProduct.company_id == company, LoanProduct.is_active.is_(True),
        LoanProduct.id == UUID(os.environ["BORROWER_PORTAL_PRODUCT_ID"])).one_or_none()


def minor(value):
    cents = Decimal(value) * 100
    if not cents.is_finite() or cents < 0 or cents != int(cents):
        raise HTTPException(503, "Invalid ledger data")
    return int(cents)


def summary(row):
    return dict(reference=row.application_reference, status=row.status,
                amount_minor=minor(row.requested_amount), months=row.term_count,
                submitted_at=getattr(row, "submitted_at", None), created_at=getattr(row, "created_at", None),
                reviewed_at=getattr(row, "reviewed_at", None), approved_at=getattr(row, "approved_at", None),
                rejected_at=getattr(row, "rejected_at", None),
                approved_minor=minor(row.approved_amount) if getattr(row, "approved_amount", None) is not None else None)


def facility(loan):
    return dict(reference=loan.loan_reference, status=loan.status, balance_minor=minor(loan.balance),
                schedule=[dict(number=i.installment_number, due=i.due_date,
                               due_minor=minor(i.total_due), paid_minor=minor(i.paid_amount),
                               status=i.status)
                          for i in sorted(loan.installments, key=lambda x: x.installment_number)
                          if not i.is_superseded and not i.superseded_by_cycle_id])


@router.get("")
def portfolio(identity=Depends(member), db: Session = Depends(get_db)):
    account, _ = identity
    company, borrower = account.company_id, account.borrower_id
    loans = db.query(Loan).options(selectinload(Loan.installments)).filter(
        Loan.company_id == company, Loan.borrower_id == borrower).order_by(Loan.created_at.desc()).all()
    requests = db.query(Application).filter(
        Application.company_id == company, Application.borrower_id == borrower,
        (Application.application_reference.like("WEB-%") | (Application.status != "draft"))).order_by(Application.created_at.desc()).all()
    agreements = db.query(LoanContract, Loan).join(Loan, Loan.id == LoanContract.loan_id).filter(
        LoanContract.company_id == company, LoanContract.borrower_id == borrower,
        Loan.company_id == company, Loan.borrower_id == borrower,
        Loan.status != LoanStatus.CANCELLED, LoanContract.status.in_(VISIBLE),
    ).order_by(LoanContract.created_at.desc()).all()
    p = product(db, company)
    return dict(company_id=company, borrower_id=borrower,
                agreements=[_agreement(c, loan) for c, loan in agreements], loans=[facility(x) for x in loans],
                applications=[summary(x) for x in requests],
                product=None if not p else dict(id=p.id, name=p.name, minimum=minor(p.min_amount),
                    maximum=minor(p.max_amount), min_months=p.min_term_months,
                    max_months=min(p.max_term_months, 120)))


@router.post("/applications")
def apply(payload: Proposal, identity=Depends(member), db: Session = Depends(get_db)):
    account, user_id = identity
    company, borrower = account.company_id, account.borrower_id
    # Require the gateway's trusted mapping to match before any write.
    if payload.borrower_id != borrower or payload.company_id != company:
        raise HTTPException(403, "Mapping mismatch")
    db.query(Borrower.id).filter(Borrower.id == borrower).with_for_update().one()
    ref = "WEB-" + uuid5(company, f"{borrower}:{payload.request_id}").hex
    prior = db.query(Application).filter(
        Application.company_id == company, Application.borrower_id == borrower,
        Application.application_reference == ref).one_or_none()
    amount = Decimal(payload.amount_minor) / 100
    if prior:
        if (prior.product_id, prior.requested_amount, prior.term_count, prior.first_payment_date,
                prior.purpose) != (payload.product_id, amount, payload.months, payload.first_due, payload.purpose):
            raise HTTPException(409, "Request already used")
        return dict(company_id=company, borrower_id=borrower, application=summary(prior))
    p = product(db, company)
    today = datetime.now(timezone(timedelta(hours=2))).date()
    if (not p or p.id != payload.product_id or not p.min_amount <= amount <= p.max_amount
            or not p.min_term_months <= payload.months <= p.max_term_months
            or not today < payload.first_due <= today + timedelta(days=366)):
        raise HTTPException(422, "Check product and proposed payment date")
    policy = db.query(OriginationPolicy).filter(OriginationPolicy.company_id == company,
                                               OriginationPolicy.is_active.is_(True)).one_or_none()
    if not policy or not account.branch_id:
        raise HTTPException(409, "Staff assistance required")
    try:
        enforce_duplicate_policy(db, borrower_id=borrower, company_id=company, policy=policy)
    except HTTPException as exc:
        raise HTTPException(409, "Staff assistance required") from exc
    row = Application(company_id=company, borrower_id=borrower, branch_id=account.branch_id,
                      application_reference=ref, channel="credit_origination", application_type="new_loan",
                      product_id=p.id, requested_amount=amount, term_count=payload.months,
                      repayment_type="monthly", purpose=payload.purpose, first_payment_date=payload.first_due,
                      installment_due_dates=dates(payload.first_due, payload.months),
                      credit_committee_required=True, captured_by_user_id=user_id,
                      status="draft", application_step=1, cdas_collection_enabled=False)
    db.add(row)
    db.commit()
    return dict(company_id=company, borrower_id=borrower, application=summary(row))


@router.get("/context")
def account_context(identity=Depends(member)):
    """Active client proof also works before a borrower's first loan."""
    account, user_id = identity
    return dict(user_id=user_id, company_id=account.company_id, borrower_id=account.borrower_id)


VISIBLE = ("awaiting_signatures", "borrower_signed", "company_signed", "signed")


class Signature(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    review_id: UUID
    version: StrictInt = Field(gt=0)
    consent: bool = Field(strict=True)
    signature_name: str = Field(min_length=2, max_length=200)


def _can_sign(c, loan, party):
    return (
        os.getenv("BORROWER_PORTAL_SIGNING_COMPANY_ID") == str(c.company_id)
        and loan.status == LoanStatus.APPROVED and loan.disbursed_at is None and not c.locked_at
        and (c.terms_snapshot or {}).get("include_mandate") is False
        and ((party == "borrower" and c.status in ("awaiting_signatures", "company_signed")
              and not c.borrower_signed_at)
             or (party == "company" and c.status == "borrower_signed" and c.borrower_signed_at is not None
                 and not c.company_signed_at))
    )


def _agreement(c, loan, party="borrower"):
    return dict(id=c.id, number=c.contract_number, reference=loan.loan_reference, version=c.version,
                status=c.status, borrower_signed_at=c.borrower_signed_at,
                company_signed_at=c.company_signed_at, can_sign=_can_sign(c, loan, party))


def _document(db, c):
    from services.file_service import read_file_bytes

    file = db.query(ManagedFile).filter_by(
        id=c.pdf_file_id, company_id=c.company_id, linked_entity_type="loan_contract",
        linked_entity_id=str(c.id), category="loan_contract", is_deleted=False,
    ).first()
    if not file or file.scan_status == "quarantined":
        raise HTTPException(409, "Agreement unavailable")
    content = read_file_bytes(file)
    if not content.startswith(b"%PDF-") or len(content) > 10 * 1024 * 1024:
        raise HTTPException(409, "Agreement unavailable")
    return content


def _handle_agreement(db, contract_id, company, user_id, token, *, identity=None, staff=None, signature=None):
    from services.contract_service import update_contract_status, refresh_contract_pdf_after_signature

    party = "company" if staff else "borrower"
    query = db.query(LoanContract).filter(
        LoanContract.id == contract_id, LoanContract.company_id == company, LoanContract.status.in_(VISIBLE))
    if identity:
        query = query.filter(LoanContract.borrower_id == identity.borrower_id)
    c = query.with_for_update().one_or_none()
    if not c:
        raise HTTPException(404, "Agreement unavailable")
    loan = db.query(Loan).filter_by(id=c.loan_id, company_id=company,
                                    borrower_id=c.borrower_id).with_for_update().one_or_none()
    if not loan or loan.status == LoanStatus.CANCELLED:
        raise HTTPException(409, "Agreement unavailable")
    if staff:
        assert_branch_scope(staff, loan.branch_id)
    pdf = _document(db, c)
    session = (borrower_activation.digest(token) if identity and token.startswith("bp1_")
               else decode_token(token).get("session_jti"))
    if not session:
        raise HTTPException(403, "Verified session required")
    evidence = {"party": party, "version": c.version, "terms_hash": c.contract_hash,
                "pdf_sha256": hashlib.sha256(pdf).hexdigest(),
                "session": hashlib.sha256(str(session).encode()).hexdigest()}
    audit = dict(company_id=company, user_id=user_id, branch_id=loan.branch_id, record_id=c.id,
                 table_name="loan_contracts", entity_type="loan_contract", status="success",
                 actor_role=staff.role.value if staff else "borrower", severity="info")
    if not signature:
        item = _agreement(c, loan, party)
        review = AuditLog(**audit, action="agreement.delivered",
                          event_data={**evidence, "issued": int(time.time())})
        db.add(review)
        db.flush()
        result = dict(company_id=company, borrower_id=c.borrower_id, agreement=item,
                      review_id=review.id, pdf=base64.b64encode(pdf).decode("ascii"))
        db.commit()
        return result

    if not _can_sign(c, loan, party) or not signature.consent or signature.version != c.version:
        raise HTTPException(409, "Review the current unsigned agreement")
    review = db.query(AuditLog).filter_by(id=signature.review_id, company_id=company,
        record_id=c.id, user_id=user_id, action="agreement.delivered").first()
    if (not review or not 0 <= time.time() - review.event_data["issued"] <= 600
            or any(review.event_data.get(k) != v for k,v in evidence.items())):
        raise HTTPException(409, "Review this version again")
    person = db.query(Person).filter_by(user_id=user_id).one_or_none()
    if (not person or not person.full_name or
            person.full_name.casefold().split() != signature.signature_name.casefold().split()):
        raise HTTPException(422, "Use your registered full name")
    now = datetime.now(timezone.utc)
    if staff:
        if db.query(Borrower).filter_by(id=c.borrower_id, user_id=user_id).first():
            raise HTTPException(403, "Independent signer required")
        c.company_signed_at, c.company_signature_method, c.company_signer_user_id = now, "electronic", user_id
    else:
        c.borrower_signed_at, c.borrower_signature_method = now, "electronic"
        c.borrower_signature_name = person.full_name
    update_contract_status(c)
    refresh_contract_pdf_after_signature(db, contract=c, requested_by_user_id=user_id)
    db.add(AuditLog(**audit, action="agreement.electronic_signature",
                    event_data={**evidence, "review_id": str(review.id), "consent": True,
                                "consent_version": "agreement-only-v1", "signed_version": c.version,
                                "signed_pdf_sha256": hashlib.sha256(_document(db, c)).hexdigest()}))
    result = dict(company_id=company, borrower_id=c.borrower_id, agreement=_agreement(c, loan, party))
    db.commit()
    return result


@router.post("/agreements/{contract_id}/review")
def review_agreement(contract_id: UUID, identity=Depends(member), db: Session = Depends(get_db),
                     token=Depends(oauth2_scheme)):
    account, user_id = identity
    return _handle_agreement(db, contract_id, account.company_id, user_id, token, identity=account)


@router.post("/agreements/{contract_id}/sign")
def sign_agreement(contract_id: UUID, signature: Signature, identity=Depends(member),
                   db: Session = Depends(get_db), token=Depends(oauth2_scheme)):
    account, user_id = identity
    return _handle_agreement(db, contract_id, account.company_id, user_id, token,
                             identity=account, signature=signature)


@router.post("/company/agreements/{contract_id}/review")
def company_review(contract_id: UUID, response: Response, context: TenantContext = Depends(get_user_context),
                   db: Session = Depends(get_db), token=Depends(oauth2_scheme)):
    response.headers["Cache-Control"] = "no-store"
    require_tenant_roles(context, COMPANY_MANAGEMENT_ROLES | {UserRole.BRANCH_MANAGER})
    return _handle_agreement(db, contract_id, context.company_id, context.user.id, token, staff=context)


@router.post("/company/agreements/{contract_id}/sign")
def company_sign(contract_id: UUID, signature: Signature, response: Response,
                 context: TenantContext = Depends(get_user_context), db: Session = Depends(get_db),
                 token=Depends(oauth2_scheme)):
    response.headers["Cache-Control"] = "no-store"
    require_tenant_roles(context, COMPANY_MANAGEMENT_ROLES | {UserRole.BRANCH_MANAGER})
    return _handle_agreement(db, contract_id, context.company_id, context.user.id, token,
                             staff=context, signature=signature)
