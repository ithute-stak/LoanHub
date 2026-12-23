"""Single-use, approval-bound cash correction. No general-purpose ledger unlock."""
import os
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import text

from database.models.enums import OpeningSourceType, PaymentMethod, PaymentStatus, TreasuryDayStatus
from database.models.governance_control import PaymentAdjustment
from database.models.payment import PaymentTransaction
from database.models.treasury import BranchDailyLedger, BranchOpeningSource
from services.governance_control_service import _reverse_cash_settlement, ensure_accounting_period_open
from services.treasury_service import recalculate_daily_ledger, reopen_daily_ledger
from services.webhook_outbox_service import enqueue_webhook


def permitted(ctx, item, row):
    grant = os.getenv("LOANHUB_SINGLE_REVERSAL", "")
    record = item.payload.get("reversal_approval") or {}
    if not grant or not record or "reversal_execution" in item.payload:
        return False
    expected = "|".join(map(str, (
        ctx.company_id, row["branch_id"], ctx.user.id, item.id, row["loan_id"], row["reference"],
        row["quote_id"], row["payment_id"], row["amount"], row["balance_before"],
        row["posted"].date(), record.get("version"), record.get("approved_at"),
    )))
    return (grant == expected and not ctx.is_platform_admin
            and ctx.staff and ctx.staff.is_active and ctx.staff.company_id == ctx.company_id
            and ctx.staff.user_id == ctx.user.id and item.company_id == ctx.company_id
            and item.branch_id == row["branch_id"] and item.resource_id == str(row["quote_id"])
            and item.status == "approved" and item.requested_by_user_id == item.decided_by_user_id == ctx.user.id
            and item.payload["finding"]["classification"] == "unpaid"
            and (item.payload.get("requester_decision") or {}).get("outcome") == "unpaid"
            and record.get("mode") == "approval_only" and record.get("reviewed") is True
            and record.get("approved_by") == str(ctx.user.id) and record.get("review_id") == str(item.id)
            and record.get("payment_id") == str(row["payment_id"]) and record.get("journal") == row["journal"]
            and record.get("amount") == str(row["amount"]) and record.get("reference") == row["reference"]
            and record.get("projected_balance") == str(row["balance_before"]) and row["adjustment"] is None)


def compatible(result):
    days = result["days"]
    return (bool(days) and days[0]["status"] == "auto_submitted"
            and all(d["declared"] is None and not d["issues"] and d["projected"] is not None
                    and (d["status"] == "auto_submitted" or
                         (d["date"] == result["as_of"] and d["status"] == "open")) for d in days))


def require(ok):
    if not ok:
        raise HTTPException(409, "The settlement or cash book changed. No correction posted. Refresh the case.")


def lock_books(db, ctx, row, today):
    start = row["posted"].date()
    company, branch = ctx.company_id, row["branch_id"]
    books = db.query(BranchDailyLedger).filter(
        BranchDailyLedger.company_id == company, BranchDailyLedger.branch_id == branch,
        BranchDailyLedger.business_date >= start,
    ).order_by(BranchDailyLedger.business_date).with_for_update().all()
    require(len(books) == (today - start).days + 1 and books[-1].business_date == today)
    sources = db.query(BranchOpeningSource).filter(
        BranchOpeningSource.company_id == company, BranchOpeningSource.branch_id == branch,
        BranchOpeningSource.daily_ledger_id.in_([d.id for d in books]),
        BranchOpeningSource.is_voided.is_(False),
    ).order_by(BranchOpeningSource.id).with_for_update().all()
    by_day = {s.daily_ledger_id: s for s in sources}
    require(len(sources) == len(by_day) == len(books))
    for book in books:
        src = by_day.get(book.id)
        require(src and src.is_system_generated and src.is_confirmed and src.currency == "LSL"
                and src.source_type == OpeningSourceType.PREVIOUS_CLOSING
                and src.payment_method == PaymentMethod.CASH and src.amount == book.opening_balance
                and not book.pending_entry_count and not book.reviewed_at and not book.submitted_by_user_id
                and book.declared_closing_balance is None)
        ensure_accounting_period_open(db, company_id=company, entry_date=book.business_date)
    db.execute(text("SELECT id FROM repayment_installments WHERE loan_id=:loan ORDER BY id FOR UPDATE"),
               {"loan": row["loan_id"]})
    db.execute(text("SELECT id FROM treasury_entries WHERE company_id=:company AND branch_id=:branch "
                    "AND daily_ledger_id = ANY(:ids) ORDER BY id FOR UPDATE"),
               {"company": company, "branch": branch, "ids": [b.id for b in books]})
    return books, by_day


def post(db, ctx, row, item, result, books, sources, reason, version):
    """Caller owns the transaction. Keep original submissions and prior decisions intact."""
    require(compatible(result) and len(books) == len(result["days"]))
    actor, amount = ctx.user.id, row["amount"]
    payment = db.get(PaymentTransaction, row["payment_id"])
    require(payment and payment.status == PaymentStatus.SUCCEEDED and payment.currency == "LSL"
            and payment.company_id == ctx.company_id and payment.loan_id == row["loan_id"]
            and payment.payment_method == PaymentMethod.CASH and payment.amount == amount)
    require(not db.query(PaymentAdjustment).filter_by(payment_id=payment.id).first())
    note = f"Single-use correction {row['reference']} / review {item.id} / {actor}: {reason}"
    first = books[0]
    require(first.status == TreasuryDayStatus.AUTO_SUBMITTED)
    reopen_daily_ledger(db, first, reason=note)
    _reverse_cash_settlement(db, payment, actor, note)
    # SessionLocal disables autoflush. Include the void in the original day's
    # aggregates before relocking and validating the full carry chain.
    db.flush()
    recalculate_daily_ledger(db, first)
    first.status = TreasuryDayStatus.AUTO_SUBMITTED
    first.notes = (first.notes or "") + "\nRelocked in the same correction."
    audit = []
    for n, (book, d) in enumerate(zip(books, result["days"])):
        require(book.business_date == d["date"])
        if n:
            src = sources[book.id]
            require(src.amount == d["opening"] and d["new_opening"] == books[n-1].expected_closing_balance)
            src.amount = d["new_opening"]
            db.flush()
            recalculate_daily_ledger(db, book)
        require(book.opening_balance == d["new_opening"] and book.total_money_in == d["new_incoming"]
                and book.total_money_out == d["outgoing"] and book.expected_closing_balance == d["projected"])
        audit.append(dict(day=str(book.business_date), ledger_id=str(book.id), source_id=str(sources[book.id].id),
                          before=str(d["closing"]), after=str(d["projected"])))
    db.flush()
    restored = db.execute(text("SELECT balance FROM client_company_loan WHERE id=:loan AND company_id=:company"),
                          {"loan": row["loan_id"], "company": ctx.company_id}).scalar_one()
    require(restored == result["loan"]["balance"] and restored == row["balance_before"])
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    payment.status = PaymentStatus.REVERSED
    adjustment = PaymentAdjustment(company_id=ctx.company_id, payment_id=payment.id,
                                   approval_request_id=item.id, adjustment_type="reversal", amount=amount,
                                   currency=payment.currency, reason=note, status="completed",
                                   idempotency_key=f"single-cash-reversal:{payment.id}",
                                   requested_by_user_id=actor, approved_by_user_id=actor, approved_at=now,
                                   completed_at=now)
    db.add(adjustment)
    db.flush()
    item.payload = {**item.payload, "reversal_execution": dict(
        mode="single_requester_exception", actor=str(actor), at_utc=now.isoformat(), reason=reason,
        adjustment_id=str(adjustment.id), preview=version, days=audit)}
    enqueue_webhook(db, company_id=ctx.company_id, event_type="payment.adjustment.updated",
                    aggregate_type="payment_adjustment", aggregate_id=str(adjustment.id),
                    idempotency_key=f"payment-adjustment:{adjustment.id}:completed",
                    payload=dict(id=str(adjustment.id), payment_id=str(payment.id), type="reversal",
                                 amount=str(amount), currency=payment.currency, status="completed"))
    return {"status": "completed", "id": adjustment.id}
