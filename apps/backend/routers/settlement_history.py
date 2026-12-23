"""Review early cash postings, reused proof references and subsequent borrowing."""
import hashlib
import json
import os
from datetime import date, datetime, timezone
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.access_control import (
    COMPANY_MANAGEMENT_ROLES, FINANCE_ROLES, TenantContext, get_tenant_context,
    require_tenant_roles,
)
from database.models.governance_control import ApprovalRequest
from database.models.payment import PaymentTransaction
from database.session import get_db
from services.governance_control_service import (
    create_approval, decide_approval, request_payment_adjustment,
)
from services import single_settlement_reversal as single
from services.settlement_reversal_preview import preview
from utils.payment_dates import current_payment_date

router = APIRouter(prefix="/settlement-history")
ACTION = "historical_cash_reconciliation"
RESOURCE = "loan_early_settlement"


# Keep different_date for older clients and receipt-date discrepancies.
Outcome = Literal["verified", "different_date", "reborrowed", "top_up", "unpaid", "incorrect_entry"]


class Finding(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    classification: Outcome | Literal["investigating"]
    evidence: str = Field(min_length=5, max_length=180)
    notes: str = Field(min_length=10, max_length=1000)
    received_on: date | None = None
    previous_id: UUID | None = None
    expected_amount: str = Field(max_length=32)


class Decision(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    approve: bool
    outcome: Outcome | None = None
    received_on: date | None = None
    reason: str = Field(min_length=10, max_length=600)
    evidence: str = Field(min_length=5, max_length=180)


def scope(context: TenantContext = Depends(get_tenant_context)):
    require_tenant_roles(context, FINANCE_ROLES)
    if not context.company_id:
        raise HTTPException(403, "Select an active company")
    return context


# Historical timestamps are UTC without timezone. Use the business date in Lesotho.
SOURCE = """
 WITH proof_counts AS (
    SELECT lower(btrim(t.proof_reference)) AS proof_key, count(*) AS uses
    FROM payment_transactions t
    JOIN client_company_loan original ON original.company_id=t.company_id AND original.id=t.loan_id
    WHERE t.company_id=:company AND t.payment_method='cash' AND t.status='SUCCEEDED'
      AND t.purpose='LOAN_REPAYMENT' AND nullif(btrim(t.proof_reference),'') IS NOT NULL
      /* proof_scope */
    GROUP BY lower(btrim(t.proof_reference))
 )
 SELECT nullif(btrim(p.proof_reference),'') AS proof,
        coalesce(refs.uses,0) AS proof_uses,
        q.settlement_date>CAST(timezone('Africa/Maseru',q.settled_at AT TIME ZONE 'UTC') AS date) AS premature,
        candidate.*,
        q.id AS quote_id, l.id AS loan_id, p.id AS payment_id, l.branch_id,
        l.loan_reference AS reference, l.folio_number AS folio,
        timezone('Africa/Maseru',l.disbursed_at AT TIME ZONE 'UTC') AS disbursed,
        timezone('Africa/Maseru',q.settled_at AT TIME ZONE 'UTC') AS posted,
        q.settlement_date AS effective, q.settlement_amount AS amount,
        q.unearned_interest_rebate AS rebate, q.original_balance AS balance_before,
        q.settlement_principal AS principal, q.settlement_interest AS interest,
        l.balance AS current_balance, l.status AS loan_status, q.status AS quote_status,
        p.status AS payment_status, p.amount AS recorded_amount,
        p.initiated_by_user_id AS poster, p.verified_by_user_id AS verifier,
        q.settled_by_user_id AS settler,
        p.provider_payload->>'early_settlement_id' AS linked_quote,
        nullif(btrim(p.proof_reference),'') IS NOT NULL AS has_reference,
        (SELECT count(*) FROM client_company_loan later
          WHERE later.company_id=l.company_id AND later.borrower_id=l.borrower_id
            AND later.id<>l.id AND later.disbursed_at>q.settled_at
            /* later_scope */ AND later.balance>0) AS later_open,
        (SELECT r.receipt_number FROM payment_receipts r
          WHERE r.company_id=p.company_id AND r.payment_id=p.id
          ORDER BY r.created_at DESC LIMIT 1) AS receipt,
        (SELECT r.principal_amount FROM payment_receipts r
          WHERE r.company_id=p.company_id AND r.payment_id=p.id
          ORDER BY r.created_at DESC LIMIT 1) AS receipt_principal,
        (SELECT j.entry_number FROM journal_entries j WHERE j.company_id=p.company_id
          AND j.reference_type='payment_transaction' AND j.reference_id=CAST(p.id AS text)
          ORDER BY j.created_at DESC LIMIT 1) AS journal,
        (SELECT adj.status FROM payment_adjustments adj
          WHERE adj.company_id=p.company_id AND adj.payment_id=p.id
          ORDER BY adj.created_at DESC LIMIT 1) AS adjustment
 FROM loan_early_settlements q
 JOIN client_company_loan l ON l.id=q.loan_id AND l.company_id=q.company_id
 JOIN payment_transactions p ON p.id=q.payment_id AND p.company_id=q.company_id
    AND p.loan_id=q.loan_id AND p.borrower_id=l.borrower_id
 LEFT JOIN proof_counts refs ON refs.proof_key=lower(btrim(p.proof_reference))
 LEFT JOIN LATERAL (
    SELECT n.loan_reference AS next_reference, n.status AS next_status,
           n.principal_amount AS next_principal, n.id AS next_id,
           timezone('Africa/Maseru',a.created_at AT TIME ZONE 'UTC') AS applied_at,
           timezone('Africa/Maseru',n.approved_at AT TIME ZONE 'UTC') AS approved_at,
           timezone('Africa/Maseru',n.disbursed_at AT TIME ZONE 'UTC') AS paid_out_at,
           floor(extract(epoch FROM (a.created_at-q.settled_at))) AS delay_seconds,
           a.captured_by_user_id=p.initiated_by_user_id AS same_operator,
           a.captured_by_user_id AS next_operator, n.approved_by_user_id AS next_approver,
           n.disbursed_by_user_id AS next_disburser,
           CASE WHEN n.disbursed_at IS NOT NULL AND payout.entries=1
                THEN payout.amount END AS cash_out
    FROM client_company_loan n
    JOIN direct_loan_applications a ON a.id=n.direct_application_id AND a.loan_id=n.id
      AND a.company_id=n.company_id AND a.borrower_id=n.borrower_id
    LEFT JOIN LATERAL (
        SELECT count(*) AS entries, sum(d.amount) AS amount
        FROM payment_transactions d
        WHERE d.company_id=n.company_id AND d.borrower_id=n.borrower_id AND d.loan_id=n.id
          AND d.purpose='LOAN_DISBURSEMENT' AND d.payment_method='cash' AND d.status='SUCCEEDED'
    ) payout ON true
    WHERE n.company_id=l.company_id AND n.borrower_id=l.borrower_id AND n.id<>l.id
      AND a.created_at BETWEEN q.settled_at AND q.settled_at + interval '24 hours'
      AND a.application_type='new_loan' AND n.approved_at>=a.created_at
      AND (n.disbursed_at IS NOT NULL OR n.status='approved')
      AND NOT coalesce(n.is_top_up,false) AND n.parent_loan_id IS NULL AND a.parent_loan_id IS NULL
      AND coalesce(n.top_up_settlement_amount,0)=0 AND coalesce(a.top_up_settlement_amount,0)=0
      AND NOT EXISTS (SELECT FROM loan_top_up_settlements u WHERE u.company_id=n.company_id
                      AND (u.new_loan_id=n.id OR u.parent_loan_id=l.id))
      AND NOT EXISTS (SELECT FROM loan_rollover_transfers v WHERE v.company_id=n.company_id
                      AND (v.child_loan_id=n.id OR v.parent_loan_id=l.id))
      /* candidate_scope */
    ORDER BY a.created_at, n.id LIMIT 1
 ) candidate ON true
 WHERE q.company_id=:company AND p.payment_method='cash'
   AND q.status IN ('settled','reversed')
   AND (q.settlement_date>CAST(timezone('Africa/Maseru',q.settled_at AT TIME ZONE 'UTC') AS date)
        OR refs.uses>1
        -- Later borrowing is context only. Retain previously submitted cases for review.
        OR EXISTS (SELECT 1 FROM approval_requests prior
                   WHERE prior.company_id=q.company_id AND prior.resource_id=CAST(q.id AS text)
                     AND prior.action_type='historical_cash_reconciliation'
                     AND prior.resource_type='loan_early_settlement'))
"""


def source(db, ctx, quote_id=None, *, lock=True):
    sql = SOURCE
    params = {"company": ctx.company_id}
    if ctx.branch_id and ctx.role not in COMPANY_MANAGEMENT_ROLES and not ctx.is_platform_admin:
        sql = sql.replace("/* later_scope */", "AND later.branch_id=:branch")
        sql = sql.replace("/* proof_scope */", "AND original.branch_id=:branch")
        sql = sql.replace("/* candidate_scope */", "AND n.branch_id=:branch AND a.branch_id=:branch")
        sql += " AND l.branch_id=:branch"
        params["branch"] = ctx.branch_id
    if quote_id:
        sql += " AND q.id=:quote"
        if lock:
            sql += " FOR UPDATE OF p, q, l"
        params["quote"] = quote_id
    else:
        sql += " ORDER BY (CAST(l.disbursed_at AT TIME ZONE 'UTC' AT TIME ZONE 'Africa/Maseru' AS date) = CAST(q.settled_at AT TIME ZONE 'UTC' AT TIME ZONE 'Africa/Maseru' AS date)) DESC NULLS LAST, p.proof_reference IS NULL DESC, q.settled_at"
    return db.execute(text(sql), params).mappings().all()


def history(db, ctx, ids):
    return db.query(ApprovalRequest).filter(
        ApprovalRequest.company_id == ctx.company_id,
        ApprovalRequest.action_type == ACTION,
        ApprovalRequest.resource_type == RESOURCE,
        ApprovalRequest.resource_id.in_(ids),
    ).order_by(ApprovalRequest.created_at.desc(), ApprovalRequest.id.desc())


STAFF = ("poster", "verifier", "settler", "next_operator", "next_approver", "next_disburser")


def can_review(row, user):
    return all(row.get(key) != user for key in STAFF)


def requester_allowed(item, user):
    # A grant is pinned to one tenant, requester and explicit review IDs, never loan IDs.
    if item.status != "pending" or item.requested_by_user_id != user:
        return False
    config = os.getenv("LOANHUB_HISTORICAL_REVIEW_GRANT", "")
    try:
        company, requester, ids = config.split(":")
        allowed = {UUID(value) for value in ids.split(",")}
        return (item.action_type == ACTION and item.resource_type == RESOURCE
                and item.company_id == UUID(company) and user == UUID(requester)
                and item.id in allowed)
    except ValueError:
        return False


def record_requester_review(db, row, item, user, data):
    if not requester_allowed(item, user):
        raise HTTPException(403, "An independent reviewer is required")
    if data.approve:
        if not data.outcome:
            raise HTTPException(422, "Select a verified outcome before confirming")
        validate(Finding(classification=data.outcome, received_on=data.received_on,
                         evidence=data.evidence, notes=data.reason, expected_amount=str(row["amount"])), row)
    elif data.outcome or data.received_on:
        raise HTTPException(422, "A rejection cannot confirm a settlement outcome")
    # Preserve the original submission, including the initial investigation status.
    item.payload = {**item.payload, "requester_decision": data.model_dump(mode="json")}
    item.status = "approved" if data.approve else "rejected"
    item.decided_by_user_id = user
    item.decided_at = datetime.now(timezone.utc).replace(tzinfo=None)
    item.decision_reason = f"Requester review — {data.evidence} — {data.reason}"
    db.add(item)


def independent(row, item, user):
    return user != item.requested_by_user_id and can_review(row, user)


def source_matches(row, item):
    saved = item.payload["source"]
    current = snapshot(row)
    # Pre-detection reviews have no replacement fields. Still check every original field.
    if "premature" not in saved and row.get("premature"):
        current = {k: v for k, v in current.items() if k not in DETECTION_FIELDS}
    return current == saved


DETECTION_FIELDS = {
    "proof", "proof_uses", "premature", "next_reference", "next_status", "next_principal",
    "next_id", "applied_at", "approved_at", "paid_out_at", "delay_seconds", "same_operator",
    "next_operator", "next_approver", "next_disburser", "cash_out",
}


def detection(row):
    return {
        "later_application": row.get("next_id") is not None,
        "reused": (row.get("proof_uses") or 0) > 1,
    }


def snapshot(row):
    return {k: str(v) if v is not None else None for k, v in row.items() if k != "adjustment"}


def check_source(row):
    if (row["quote_status"] != "settled" or row["payment_status"] != "SUCCEEDED"
            or row["linked_quote"] != str(row["quote_id"]) or row["amount"] != row["recorded_amount"]
            or row["current_balance"] != 0 or row["loan_status"].lower() != "completed"
            or row["adjustment"] not in (None, "rejected")):
        raise HTTPException(409, "Source payment changed or has an adjustment. Refresh before proceeding.")


def locked(db, ctx, quote_id):
    rows = source(db, ctx, quote_id)
    if not rows:
        raise HTTPException(404, "Settlement not found")
    row = rows[0]
    latest = history(db, ctx, [str(quote_id)]).with_for_update().first()
    return row, latest


@router.get("")
def queue(ctx: TenantContext = Depends(scope), db: Session = Depends(get_db)):
    rows = source(db, ctx)
    events = {}
    for item in history(db, ctx, [str(r["quote_id"]) for r in rows]).all():
        events.setdefault(item.resource_id, []).append({
            "id": item.id, "status": item.status, "created": item.created_at,
            "can_self_review": requester_allowed(item, ctx.user.id),
            "requester_decision": item.payload.get("requester_decision"),
            "finding": item.payload["finding"], "decision": item.decision_reason,
            "decided": item.decided_at, "own": item.requested_by_user_id == ctx.user.id,
            "requester": item.requested_by_user_id, "checker": item.decided_by_user_id,
        })
    result = []
    for row in rows:
        trail = events.get(str(row["quote_id"]), [])
        visible = {k: v for k, v in row.items() if k not in (*STAFF, "linked_quote", "next_id")}
        result.append({**visible, **detection(row), "amount": str(row["amount"]), "history": trail,
                       "can_check": can_review(row, ctx.user.id),
                       "can_request": ctx.role in COMPANY_MANAGEMENT_ROLES})
    return result


def validate(item, row):
    if item.expected_amount != str(row["amount"]):
        raise HTTPException(409, "Displayed amount changed")
    if item.classification in ("verified", "different_date", "reborrowed"):
        if not item.received_on or item.received_on > current_payment_date():
            raise HTTPException(422, "Enter the actual receipt date, no later than today")
        if row["disbursed"] and item.received_on < row["disbursed"].date():
            raise HTTPException(422, "Receipt cannot precede disbursement")
        if item.classification == "reborrowed":
            payout = row.get("paid_out_at")
            if not row.get("next_id") or not payout or payout < row["posted"] or item.received_on > payout.date():
                raise HTTPException(422, "Verify a subsequent loan disbursement on or after the cash receipt")
        elif (item.received_on == row["posted"].date()) != (item.classification == "verified"):
            raise HTTPException(422, "Receipt date conflicts with classification")
    elif item.received_on:
        raise HTTPException(422, "Only verified cash findings accept a receipt date")


@router.post("/{quote_id}/findings")
def submit(quote_id: UUID, data: Finding, ctx: TenantContext = Depends(scope), db: Session = Depends(get_db)):
    row, latest = locked(db, ctx, quote_id)
    check_source(row)
    if data.previous_id != (latest.id if latest else None) or (latest and latest.status == "pending"):
        raise HTTPException(409, "Review changed or already pending")
    validate(data, row)
    item = create_approval(
        db, company_id=ctx.company_id, branch_id=row["branch_id"], action_type=ACTION,
        resource_type=RESOURCE, resource_id=str(quote_id), requested_by_user_id=ctx.user.id,
        payload={"finding": data.model_dump(mode="json"), "source": snapshot(row)},
        idempotency_key=f"historical-settlement:{quote_id}:{uuid4()}",
    )
    result = {"id": item.id}
    db.commit()
    return result


@router.post("/{quote_id}/findings/{item_id}/decision")
def decision(quote_id: UUID, item_id: UUID, data: Decision, ctx: TenantContext = Depends(scope),
             db: Session = Depends(get_db)):
    row, item = locked(db, ctx, quote_id)
    if not item or item.id != item_id or item.status != "pending":
        raise HTTPException(409, "No matching pending review")
    own = item.requested_by_user_id == ctx.user.id
    if not independent(row, item, ctx.user.id) and not requester_allowed(item, ctx.user.id):
        raise HTTPException(403, "An independent reviewer is required")
    if data.approve:
        check_source(row)
        if not source_matches(row, item):
            raise HTTPException(409, "Source changed. Reject this finding and resubmit.")
    if own:
        record_requester_review(db, row, item, ctx.user.id, data)
    else:
        if data.outcome or data.received_on:
            raise HTTPException(422, "An independent decision cannot change the submitted finding")
        decide_approval(db, approval=item, user_id=ctx.user.id, approved=data.approve,
                        reason=f"{data.evidence} — {data.reason}")
    db.commit()
    return {"status": "approved" if data.approve else "rejected"}


@router.post("/{quote_id}/findings/{item_id}/request-reversal")
def request_reversal(quote_id: UUID, item_id: UUID, ctx: TenantContext = Depends(scope),
                     db: Session = Depends(get_db)):
    require_tenant_roles(ctx, COMPANY_MANAGEMENT_ROLES)
    row, item = locked(db, ctx, quote_id)
    check_source(row)
    if (not item or item.id != item_id or item.status != "approved"
            or item.payload.get("requester_decision")
            or item.payload["finding"]["classification"] != "unpaid"
            or not item.decided_by_user_id or not independent(row, item, item.decided_by_user_id)
            or not source_matches(row, item)):
        raise HTTPException(409, "A current independently approved unpaid finding is required")
    payment = db.get(PaymentTransaction, row["payment_id"])
    adjustment = request_payment_adjustment(
        db, company_id=ctx.company_id, branch_id=row["branch_id"], payment=payment,
        adjustment_type="reversal", amount=row["amount"],
        reason=f"No cash received. Historical settlement review {item.id}. Check all later loans before approval.",
        idempotency_key=f"historical-reversal:{item.id}", requested_by_user_id=ctx.user.id,
    )
    result = {"id": adjustment.id, "status": adjustment.status}
    db.commit()
    return result


@router.get("/{quote_id}/findings/{item_id}/reversal-preview")
def reversal_preview(quote_id: UUID, item_id: UUID, response: Response, ctx: TenantContext = Depends(scope),
                     db: Session = Depends(get_db)):
    require_tenant_roles(ctx, COMPANY_MANAGEMENT_ROLES)
    response.headers["Cache-Control"] = "private, no-store"
    rows = source(db, ctx, quote_id, lock=False)
    if not rows:
        raise HTTPException(404, "Settlement not found")
    row = rows[0]
    check_source(row)
    item = history(db, ctx, [str(quote_id)]).first()
    if not item or item.id != item_id or item.status != "approved" or not source_matches(row, item):
        raise HTTPException(409, "Refresh the case and review the current settlement first.")
    decision = item.payload.get("requester_decision")
    outcome = decision.get("outcome") if decision else item.payload["finding"]["classification"]
    if outcome != "unpaid":
        raise HTTPException(409, "A confirmed no-repayment finding is required.")
    checked = bool(not decision and item.decided_by_user_id and independent(row, item, item.decided_by_user_id))
    result = preview(db, ctx.company_id, row, current_payment_date(), checked)
    result["approval_record"] = item.payload.get("reversal_approval")
    if single.permitted(ctx, item, row) and single.compatible(result):
        result["execution_version"] = projection_version(item, result)
        result["warnings"] = ["One-time requester exception. Only explicit execution can reopen and relock the original day.",
                              *[w for w in result["warnings"] if "negative" in w.lower()]]
    if approval_allowed(ctx, row, item) and reconciled(result):
        result["approval_version"] = projection_version(item, result)
    return result


class ApprovalOnly(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    evidence: str = Field(min_length=5, max_length=180)
    reason: str = Field(min_length=10, max_length=600)
    reviewed: Literal[True]


def approval_allowed(ctx, row, item):
    # A single exact grant. No lists, wildcards, inherited grants or later revisions.
    grant = os.getenv("LOANHUB_REVERSAL_APPROVAL_ONLY", "")
    if not grant or item.payload.get("reversal_approval") is not None:
        return False
    expected = ":".join(map(str, (ctx.company_id, ctx.user.id, item.id, row["quote_id"],
                                  row["payment_id"], row["reference"], row["amount"])))
    return (grant == expected and item.company_id == ctx.company_id
            and item.requested_by_user_id == item.decided_by_user_id == ctx.user.id
            and item.status == "approved" and item.payload["finding"]["classification"] == "unpaid"
            and (item.payload.get("requester_decision") or {}).get("outcome") == "unpaid"
            and row["adjustment"] is None)


def reconciled(result):
    return bool(result["days"]) and all(not d["issues"] and d["projected"] is not None
                                        for d in result["days"])


def projection_version(item, result):
    fields = {key: result[key] for key in ("as_of", "loan", "journal", "lines", "days", "warnings")}
    data = json.dumps([item.id, fields], sort_keys=True, default=str)
    return hashlib.sha256(data.encode()).hexdigest()


@router.post("/{quote_id}/findings/{item_id}/reversal-approval-only")
def approve_only(quote_id: UUID, item_id: UUID, data: ApprovalOnly,
                 ctx: TenantContext = Depends(scope), db: Session = Depends(get_db)):
    """Record a management decision only. Never create or approve a payment adjustment."""
    require_tenant_roles(ctx, COMPANY_MANAGEMENT_ROLES)
    row, item = locked(db, ctx, quote_id)
    check_source(row)
    if not item or item.id != item_id or not approval_allowed(ctx, row, item):
        raise HTTPException(403, "Approval is unavailable for this account or revision.")
    if not source_matches(row, item):
        raise HTTPException(409, "Settlement changed. Refresh the case.")
    result = preview(db, ctx.company_id, row, current_payment_date(), False)
    if not reconciled(result) or data.version != projection_version(item, result):
        raise HTTPException(409, "The projection changed or cannot be reconciled. Refresh the preview.")
    # Never overwrite the original finding, requester decision or independent-review gate.
    record = dict(mode="approval_only", approved_at=datetime.now(timezone.utc).isoformat(),
                  approved_by=str(ctx.user.id), review_id=str(item.id), payment_id=str(row["payment_id"]),
                  reference=row["reference"], amount=str(row["amount"]), journal=result["journal"],
                  projected_balance=str(result["loan"]["balance"]), **data.model_dump())
    item.payload = {**item.payload, "reversal_approval": record}
    db.commit()
    return record


class ExecuteSingle(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmation: str = Field(max_length=128)
    reason: str = Field(min_length=10, max_length=400)
    acknowledge: Literal[True]


@router.post("/{quote_id}/findings/{item_id}/execute-single-reversal")
def execute_single(quote_id: UUID, item_id: UUID, data: ExecuteSingle,
                   ctx: TenantContext = Depends(scope), db: Session = Depends(get_db)):
    require_tenant_roles(ctx, COMPANY_MANAGEMENT_ROLES)
    try:
        row, item = locked(db, ctx, quote_id)
        check_source(row)
        if not item or item.id != item_id or not single.permitted(ctx, item, row):
            raise HTTPException(403, "No execution permission for this revision.")
        if data.confirmation != f"REVERSE {row['reference']} {row['amount']:.2f}":
            raise HTTPException(422, "Type the exact loan reference and amount as shown.")
        single.require(source_matches(row, item))
        today = current_payment_date()
        books, sources = single.lock_books(db, ctx, row, today)
        result = preview(db, ctx.company_id, row, today, False)
        single.require(data.version == projection_version(item, result) and single.compatible(result))
        outcome = single.post(db, ctx, row, item, result, books, sources, data.reason, data.version)
        db.commit()
        return outcome
    except Exception:
        db.rollback()
        raise
