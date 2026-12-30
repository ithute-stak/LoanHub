"""Read-only registration preview. Only LoanHub computes capacity and validates payroll."""
from decimal import Decimal
from secrets import compare_digest
from time import time
from typing import Annotated, Literal
from uuid import UUID

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictInt, ValidationError
from starlette.concurrency import run_in_threadpool

from backend.app.loanhub_staff_verifier import (
    LoanHubStaffVerifier, StaffVerificationTemporary, StaffVerificationUnavailable,
)
from backend.app.staff_authorization import StaffAccessDenied, StaffPermission, require_staff_permission
from .gateway import API, PUBLIC, staff_session_current

Money = Annotated[str, Field(pattern=r"^[0-9]{1,12}([.][0-9]{1,2})?$")]
Result = Annotated[str, Field(pattern=r"^-?[0-9]{1,16}[.][0-9]{2}$")]
PATH = "/api/v1/staff/clients/registration-budget"


class Payroll(BaseModel, extra="forbid"):
    gross: Money
    net: Money
    deductions: Money
    receipt: str = Field(pattern=r"^[0-9]{10}[.][a-f0-9]{64}$", repr=False)
    signature: str = Field(pattern=r"^[a-f0-9]{64}$", repr=False)


class Budget(BaseModel, extra="forbid"):
    branch_id: UUID
    net: Money | None = None
    payroll: Payroll | None = None
    review_scope: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$", repr=False)
    living: Money
    debt: Money
    loanhub: Money
    tracked: Money
    payroll_debt: Money
    dependants: StrictInt = Field(ge=0, le=999)


class Estimate(BaseModel, extra="forbid"):
    disposable: Result
    estimate: Result
    payroll_debt: Result
    source: Literal["manual", "matched_payslip"]
    monthly_commitments: Result
    outside_payroll: Result
    allowances: Result
    minimum_remaining: Result
    remaining: Result
    limiting_factors: list[Literal["debt_ratio", "minimum_remaining", "disposable_share",
                                   "instalment_share", "minimum_income"]]


def reply(status, data=None):
    return JSONResponse(data if data is not None else {"code": "ESTIMATE_UNAVAILABLE"},
                        status_code=status, headers={"Cache-Control": "private, no-store",
                                                     "Referrer-Policy": "no-referrer"})


def authorize_staff(cfg, company, cookie, csrf, branch=None):
    try:
        record = cfg.store.resolve(cookie)
    except StaffVerificationTemporary:
        return reply(503)
    if not record or not compare_digest(csrf, record.csrf_token):
        return reply(403)
    verifier = cfg.verifier
    try:
        staff = verifier.verify(record.access_token)
        if verifier._use_staff_context:
            # Membership alone is insufficient for lending. Recheck verified identity.
            verified = LoanHubStaffVerifier(origin=API, public_key=verifier._public_key,
                batlokoa_company_id=company, client=verifier._client, company_lending=True
            ).verify(record.access_token)
            if (verified.user_id, verified.company_id, verified.role, verified.branch_ids) != (
                    staff.user_id, staff.company_id, staff.role, staff.branch_ids):
                return reply(403)
        require_staff_permission(staff, expected_company_id=company, branch_id=branch if branch is not None else next(iter(staff.branch_ids), UUID(int=0)),
                                 permission=StaffPermission.REGISTER_CLIENT)
    except StaffVerificationTemporary:
        return reply(503)
    except (StaffAccessDenied, StaffVerificationUnavailable):
        return reply(403)

    return record, staff


def estimate(cfg, company, cookie, csrf, body, transport, review=None):
    authorized = authorize_staff(cfg, company, cookie, csrf, body.branch_id)
    if not isinstance(authorized, tuple):
        return authorized
    record, staff = authorized

    if (body.payroll is None) == (body.net is None):
        return reply(422)
    if body.payroll is not None:
        if (review is None or not body.review_scope or not review.accepts(
                staff, record, body.branch_id, body.payroll, body.review_scope)):
            return reply(403)
    elif body.review_scope is not None:
        return reply(422)
    net = body.payroll.net if body.payroll else body.net
    # Check the public receipt deadline and exact reconciliation locally.
    # Only LoanHub can authenticate the receipt and income signature.
    if body.payroll and (int(body.payroll.receipt.split(".")[0]) <= time() or
            Decimal(body.payroll.gross) != Decimal(body.payroll.net) + Decimal(body.payroll.deductions)):
        return reply(422)
    payments = sum(map(Decimal, (body.tracked, body.debt, body.loanhub)))
    deducted = Decimal(body.payroll_debt)
    if (Decimal(net) <= 0 or deducted > payments or
            (body.payroll and deducted > Decimal(body.payroll.deductions))):
        return reply(422)
    headers = {"Authorization": "Bearer " + record.access_token,
               "X-Company-ID": str(company), "X-Active-Role": staff.role.lower()}
    try:
        # Do not send financial inputs after the authenticated login changes.
        if not staff_session_current(cfg, cookie, record):
            return reply(401)
        # A slow session-store recheck can consume the remaining receipt lifetime.
        if body.payroll and int(body.payroll.receipt.split(".")[0]) <= time():
            return reply(422)
        with httpx.Client(transport=transport, trust_env=False, follow_redirects=False, timeout=8) as client:
            result = client.post(API + "/api/v1/company-clients/registration-budget",
                                 headers=headers, json=body.model_dump(exclude={"branch_id", "review_scope"}, exclude_none=True))
        if result.status_code in (401, 403, 409, 422, 429):
            return reply(result.status_code)
        if (result.status_code != 200 or len(result.content) > 4096 or
                result.headers.get("content-type", "").split(";")[0] != "application/json"):
            return reply(502)
        summary = Estimate.model_validate_json(result.content)
        # Reconcile the API's reported totals only. LoanHub owns all policy calculations.
        outside = payments - deducted
        disposable = Decimal(net) - Decimal(body.living) - outside - Decimal(summary.allowances)
        estimated_instalment = Decimal(summary.estimate)
        minimum_remaining = Decimal(summary.minimum_remaining)
        remaining = Decimal(summary.remaining)
        if (summary.source != ("matched_payslip" if body.payroll else "manual")
                or estimated_instalment < 0 or Decimal(summary.payroll_debt) != deducted
                or Decimal(summary.monthly_commitments) != payments
                or Decimal(summary.outside_payroll) != outside
                or Decimal(summary.allowances) < 0 or minimum_remaining < 0
                or Decimal(summary.disposable) != disposable
                or remaining != disposable - estimated_instalment
                # A zero estimate is valid even if income is already below the minimum.
                or (estimated_instalment > 0 and remaining < minimum_remaining)):
            return reply(502)
        # Staff may sign out or change sessions while the upstream call is pending.
        if not staff_session_current(cfg, cookie, record):
            return reply(401)
        # A matched payslip may expire while the estimate is in flight.
        if body.payroll and int(body.payroll.receipt.split(".")[0]) <= time():
            return reply(422)
        return reply(200, summary.model_dump())
    except StaffVerificationTemporary:
        return reply(503)
    except (ValueError, httpx.HTTPError):
        return reply(502)


def install(app, cfg, company, *, transport=None, review=None):
    @app.post(PATH, include_in_schema=False)
    async def registration_budget(request: Request):
        headers = request.headers
        csrf = headers.get("x-csrf-token", "")
        if (headers.get("origin") != PUBLIC or headers.get("sec-fetch-site") != "same-origin"
                or headers.get("content-type", "").split(";")[0] != "application/json"
                or not csrf or not csrf.isascii() or csrf != request.cookies.get("__Host-batlokoa_staff_csrf")
                or request.query_params or any(k in headers for k in (
                    "authorization", "x-company-id", "x-active-role", "x-branch-id", "x-borrower-id"))):
            return reply(403)
        cookie = request.cookies.get("__Host-batlokoa_staff_session")
        if not cookie:
            return reply(401)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 4096:
                return reply(413)
            raw.extend(chunk)
        try:
            body = Budget.model_validate_json(raw)
        except ValidationError:
            return reply(422)
        return await run_in_threadpool(estimate, cfg, company, cookie, csrf, body, transport, review)
