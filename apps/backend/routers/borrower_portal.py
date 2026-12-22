"""Single-lender borrower self-service. No offer, approval or payment authority."""
import calendar
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy.orm import Session, selectinload

from core.security import get_current_local_user, oauth2_scheme
from database.models.borrower import Borrower
from database.models.client_loan_company import ClientCompanyLoan as Loan
from database.models.company import LoanCompany
from database.models.company_client import CompanyBorrowerAccount as Account
from database.models.enums import CompanyStatus, UserRole
from database.models.loan_product import LoanProduct
from database.models.origination import OriginationPolicy
from database.models.professional_lending import DirectLoanApplication as Application
from database.session import get_db
from services.origination_service import enforce_duplicate_policy
from utils.decode_encode_token import decode_token

router = APIRouter(prefix="/borrower-portal", tags=["Borrower self-service"])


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
           user=Depends(get_current_local_user), token=Depends(oauth2_scheme)):
    response.headers["Cache-Control"] = "no-store"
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
                amount_minor=minor(row.requested_amount), months=row.term_count)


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
        Application.application_reference.like("WEB-%")).order_by(Application.created_at.desc()).all()
    p = product(db, company)
    return dict(company_id=company, borrower_id=borrower, loans=[facility(x) for x in loans],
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
