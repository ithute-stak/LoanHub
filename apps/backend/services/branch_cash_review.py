"""Non-posting branch cash evidence. No treasury initialisation, repair or journal writes."""
import os
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from core.access_control import assert_branch_scope
from database.models.branch import CompanyBranch
from database.models.governance_control import ApprovalRequest
from database.models.treasury import BranchDailyLedger, TreasurySettings
from services.treasury_service import local_business_date

ACTION = "branch_cash_evidence"
RESOURCE = "branch_daily_ledger"


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    day: date
    kind: Literal["owner_capital", "bank_withdrawal", "branch_transfer", "other_funding", "cash_count"]
    amount: Decimal = Field(ge=0, max_digits=16, decimal_places=2, allow_inf_nan=False)
    reference: str = Field(min_length=3, max_length=90, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._/-]+$")
    notes: str = Field(min_length=5, max_length=500)
    expected_close: Decimal = Field(max_digits=16, decimal_places=2, allow_inf_nan=False)

    @field_validator("reference")
    @classmethod
    def normalize(cls, value):
        return " ".join(value.upper().split())


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    outcome: Literal["checked", "disputed"]
    reason: str = Field(min_length=5, max_length=500)


def pilot(db, ctx, branch_id: UUID):
    if (ctx.is_platform_admin or not ctx.company_id or not ctx.staff or not ctx.staff.is_active
            or ctx.staff.user_id != ctx.user.id or ctx.staff.company_id != ctx.company_id
            or str(branch_id) != os.getenv("LOANHUB_CASH_RECONCILIATION_BRANCH_ID")):
        raise HTTPException(403, "Cash review is unavailable for this branch.")
    assert_branch_scope(ctx, branch_id)
    branch = db.get(CompanyBranch, branch_id)
    if not branch or branch.company_id != ctx.company_id or not branch.is_active:
        raise HTTPException(404, "Active branch not found.")
    settings = db.query(TreasurySettings).filter_by(company_id=ctx.company_id).one_or_none()
    if not settings or settings.currency != "LSL":
        raise HTTPException(409, "Configure LSL treasury settings before review.")
    return branch, settings


# Aggregate each source separately to avoid multiplying entries by opening sources.
DAYS = text("""
WITH days AS (
 SELECT id, business_date, status, opening_balance, total_money_in, total_money_out,
        expected_closing_balance, declared_closing_balance, pending_entry_count,
        lag(expected_closing_balance) over w AS previous,
        lag(business_date) over w AS prior_day
 FROM branch_daily_ledgers
 WHERE company_id=:company AND branch_id=:branch AND business_date<=:today
 WINDOW w AS (ORDER BY business_date)
), sources AS (
 SELECT daily_ledger_id, sum(amount) AS opening,
        sum(amount) FILTER (WHERE source_type='previous_closing') AS carry,
        sum(amount) FILTER (WHERE source_type<>'previous_closing') AS added,
        bool_or(payment_method IS DISTINCT FROM 'cash' OR currency<>'LSL') AS mixed
 FROM branch_opening_sources
 WHERE company_id=:company AND branch_id=:branch AND is_confirmed AND NOT is_voided
 GROUP BY daily_ledger_id
), movements AS (
 SELECT daily_ledger_id, sum(amount) FILTER (WHERE direction='money_in') AS incoming,
        sum(amount) FILTER (WHERE direction='money_out') AS outgoing,
        bool_or(payment_method IS DISTINCT FROM 'cash' OR currency<>'LSL') AS mixed
 FROM treasury_entries
 WHERE company_id=:company AND branch_id=:branch AND NOT is_voided
   AND approval_status IN ('posted','approved')
 GROUP BY daily_ledger_id
), archive AS (
 SELECT DISTINCT ON (daily_ledger_id) daily_ledger_id, closing_balance
 FROM branch_daily_submissions WHERE company_id=:company AND branch_id=:branch
 ORDER BY daily_ledger_id, sequence_number DESC, submitted_at DESC
)
SELECT d.business_date AS day, d.status, d.opening_balance AS opening,
       coalesce(s.added,0) AS added, d.total_money_in AS incoming, d.total_money_out AS outgoing,
       d.expected_closing_balance AS closing, d.declared_closing_balance AS declared,
       a.closing_balance AS archived, d.pending_entry_count AS pending,
       coalesce(s.mixed,false) OR coalesce(m.mixed,false) AS mixed,
       coalesce(d.business_date-d.prior_day-1,0) AS gap,
       coalesce(s.carry,0)<>coalesce(d.previous,0) AS carry_error,
       (coalesce(s.opening,0)<>d.opening_balance OR coalesce(m.incoming,0)<>d.total_money_in
        OR coalesce(m.outgoing,0)<>d.total_money_out
        OR d.opening_balance+d.total_money_in-d.total_money_out<>d.expected_closing_balance) AS totals_error
FROM days d LEFT JOIN sources s ON s.daily_ledger_id=d.id
LEFT JOIN movements m ON m.daily_ledger_id=d.id LEFT JOIN archive a ON a.daily_ledger_id=d.id
ORDER BY d.business_date
""")

JOURNAL = text("""
SELECT coalesce(sum(l.debit-l.credit),0) FROM journal_entries j
JOIN journal_lines l ON l.journal_entry_id=j.id JOIN accounting_accounts a ON a.id=l.account_id
WHERE j.company_id=:company AND j.branch_id=:branch AND j.status='posted' AND j.entry_date<=:today
 AND a.company_id=:company AND a.code='1000'
""")


def records(db, ctx, branch_id):
    return db.query(ApprovalRequest).filter_by(company_id=ctx.company_id, branch_id=branch_id,
                                               action_type=ACTION, resource_type=RESOURCE)


def describe(row, user_id):
    return dict(id=row.id, **row.payload, status=row.status, own=row.requested_by_user_id == user_id,
                created=row.created_at, reviewed=row.decided_at, reason=row.decision_reason)


def report(db, ctx, branch_id):
    branch, settings = pilot(db, ctx, branch_id)
    today = local_business_date(settings)
    params = dict(company=ctx.company_id, branch=branch_id, today=today)
    days = [dict(row) for row in db.execute(DAYS, params).mappings()]
    journal = db.execute(JOURNAL, params).scalar_one()
    evidence = records(db, ctx, branch_id).order_by(ApprovalRequest.created_at.desc()).all()
    return dict(branch=branch.name, today=today, controls=settings.enforce_branch_cash_controls_enabled,
                days=days, journal=journal, exceptions=[dict(r) for r in db.execute(EXCEPTIONS, params).mappings()],
                evidence=[describe(r, ctx.user.id) for r in evidence])


def capture(db, ctx, branch_id, data):
    _, settings = pilot(db, ctx, branch_id)
    if data.day > local_business_date(settings) or (data.kind != "cash_count" and not data.amount):
        raise HTTPException(422, "Use a current or past date and a positive funding amount.")
    ledger = db.query(BranchDailyLedger).filter_by(company_id=ctx.company_id, branch_id=branch_id,
                                                   business_date=data.day).with_for_update().one_or_none()
    if not ledger or ledger.expected_closing_balance != data.expected_close:
        raise HTTPException(409, "Day unavailable or balance changed. Refresh and review the day.")
    # Keep these out of the pending payment approval queue. Only this reviewer can change status.
    key = "".join(data.reference.split())
    row = ApprovalRequest(company_id=ctx.company_id, branch_id=branch_id, action_type=ACTION,
                          resource_type=RESOURCE, resource_id=str(ledger.id), requested_by_user_id=ctx.user.id,
                          payload=data.model_dump(mode="json"), status="evidence_recorded",
                          idempotency_key=f"{ACTION}:{branch_id}:{key}")
    db.add(row)
    try:
        db.flush()
        result = describe(row, ctx.user.id)
        db.commit()
        return result
    except IntegrityError as exc:
        db.rollback()
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", "") == "uq_approval_company_idempotency":
            raise HTTPException(409, "Evidence reference already recorded for this branch.") from exc
        raise


def review(db, ctx, branch_id, record_id, data):
    pilot(db, ctx, branch_id)
    row = records(db, ctx, branch_id).filter_by(id=record_id).with_for_update().one_or_none()
    if not row:
        raise HTTPException(404, "Evidence not found.")
    if row.status != "evidence_recorded":
        raise HTTPException(409, "Evidence was already reviewed.")
    if not row.requested_by_user_id or row.requested_by_user_id == ctx.user.id:
        raise HTTPException(403, "A different authorised reviewer must check the evidence.")
    row.status = "evidence_" + data.outcome
    row.decided_by_user_id = ctx.user.id
    row.decided_at = datetime.now(timezone.utc).replace(tzinfo=None)
    row.decision_reason = data.reason
    result = describe(row, ctx.user.id)
    db.commit()
    return result


# Match by payment reference, even when the cash journal was posted on a different day.
# Do not expose journals belonging to another branch.
EXCEPTIONS = text("""
WITH movements AS (
 SELECT CAST(payment_transaction_id AS text) AS ref, d.business_date AS day,
        CASE WHEN t.is_voided THEN 0 WHEN t.direction='money_in' THEN t.amount ELSE -t.amount END AS net
 FROM treasury_entries t JOIN branch_daily_ledgers d ON d.id=t.daily_ledger_id
 WHERE t.company_id=:company AND t.branch_id=:branch AND d.company_id=:company AND d.branch_id=:branch
 AND t.payment_transaction_id IS NOT NULL AND t.payment_method='cash'
 AND t.approval_status IN ('posted','approved') AND d.business_date<=:today
), journals AS (
 SELECT j.id, j.entry_number, j.entry_date, j.reference_type, j.branch_id, j.reference_id,
        replace(j.reference_id,'reversal:payment_transaction:','') AS ref, sum(l.debit-l.credit) AS net
 FROM journal_entries j JOIN journal_lines l ON l.journal_entry_id=j.id
 JOIN accounting_accounts a ON a.id=l.account_id
 WHERE j.company_id=:company AND a.company_id=:company AND a.code='1000' AND j.status='posted'
 AND (j.branch_id=:branch OR j.branch_id IS NULL) AND j.entry_date<=:today
 GROUP BY j.id
), payments AS (
 SELECT ref, min(entry_date) AS day, string_agg(entry_number, ', ' ORDER BY entry_number) AS journal,
        sum(net) FILTER (WHERE branch_id=:branch) AS net, bool_or(branch_id IS NULL) AS unassigned
 FROM journals WHERE reference_type='payment_transaction'
 OR (reference_type='accounting_reversal' AND ref<>'' AND ref NOT LIKE 'reversal:%')
 GROUP BY ref
)
SELECT coalesce(m.day,p.day) AS day, p.journal, coalesce(m.net,0)-coalesce(p.net,0) AS difference,
       CASE WHEN p.unassigned THEN 'Journal has no branch' ELSE 'Payment and journal differ' END AS issue
FROM movements m FULL JOIN payments p USING(ref)
WHERE (m.ref IS NOT NULL OR p.net IS NOT NULL) AND coalesce(m.net,0)<>coalesce(p.net,0)
UNION ALL
SELECT entry_date, entry_number, -net, 'Legacy receipt to check'
FROM journals original
WHERE original.branch_id=:branch AND original.reference_type='legacy_folio_receipt'
 AND NOT EXISTS (
   SELECT 1 FROM journals offset_entry
   WHERE offset_entry.branch_id=original.branch_id
     AND offset_entry.reference_type='accounting_reversal'
     AND offset_entry.reference_id='reversal:legacy_folio_receipt:' || original.reference_id
     AND offset_entry.entry_date>=original.entry_date
     AND offset_entry.net=-original.net
     -- Cash alone is insufficient. The same suspense account must also clear.
     AND NOT EXISTS (
       SELECT 1 FROM journal_lines x
       WHERE x.journal_entry_id IN (original.id,offset_entry.id)
       GROUP BY x.account_id HAVING sum(x.debit-x.credit)<>0
     )
 )
ORDER BY 1 DESC
""")


def configured_branch(db, ctx):
    try:
        branch_id = UUID(os.environ.get("LOANHUB_CASH_RECONCILIATION_BRANCH_ID", ""))
        branch, _ = pilot(db, ctx, branch_id)
    except (ValueError, HTTPException):
        return None
    return {"id": branch.id, "name": branch.name}
