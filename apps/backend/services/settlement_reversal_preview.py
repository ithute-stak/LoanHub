"""Read-only projection of a historical cash settlement. Never call posting services."""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from fastapi import HTTPException
from sqlalchemy import text


SCHEDULE = """
SELECT q.calculation_snapshot->'loan_snapshot' AS original, q.installment_snapshot AS states,
       i.id, i.installment_number, i.due_date, i.principal_due, i.interest_due, i.fee_due, i.total_due
FROM loan_early_settlements q
JOIN repayment_installments i ON i.loan_id=q.loan_id
JOIN payment_transactions p ON p.id=q.payment_id AND p.company_id=q.company_id
WHERE q.company_id=:company AND q.id=:quote AND q.loan_id=:loan AND q.payment_id=:payment
  AND q.status='settled' AND p.status='SUCCEEDED' AND p.purpose='LOAN_REPAYMENT'
  AND NOT EXISTS (SELECT FROM transaction_charge_ledger_entries WHERE payment_id=p.id)
ORDER BY i.installment_number
"""

JOURNAL = """
SELECT j.id, j.entry_number, a.code, a.name, b.credit AS debit, b.debit AS credit
FROM journal_entries j
JOIN journal_lines b ON b.journal_entry_id=j.id
JOIN accounting_accounts a ON a.id=b.account_id AND a.company_id=j.company_id
WHERE j.company_id=:company AND j.branch_id=:branch AND j.status='posted'
  AND j.reference_type='payment_transaction' AND j.reference_id=CAST(:payment AS text)
  AND NOT EXISTS (SELECT FROM journal_entries v WHERE v.company_id=j.company_id
      AND v.reference_type='accounting_reversal'
      AND v.reference_id=concat('reversal:payment_transaction:',j.reference_id))
ORDER BY a.code
"""

CASH = """
WITH receipt AS (
 SELECT t.*, count(*) OVER () AS occurrences FROM treasury_entries t
 WHERE t.payment_transaction_id=:payment AND t.company_id=:company
)
SELECT d.business_date, d.status, d.opening_balance, d.total_money_in, d.total_money_out,
       d.expected_closing_balance, d.declared_closing_balance, o.opened, o.carried,
       m.inflow, m.outflow, d.id=t.daily_ledger_id AS original_day
FROM receipt t
JOIN branch_daily_ledgers d ON d.company_id=t.company_id AND d.branch_id=t.branch_id
LEFT JOIN LATERAL (
 SELECT coalesce(sum(s.amount),0) AS opened,
        sum(s.amount) FILTER (WHERE s.source_type='previous_closing' AND s.is_system_generated) AS carried
 FROM branch_opening_sources s WHERE s.daily_ledger_id=d.id AND s.company_id=d.company_id
   AND s.branch_id=d.branch_id AND s.is_confirmed AND NOT s.is_voided
) o ON true
LEFT JOIN LATERAL (
 SELECT coalesce(sum(e.amount) FILTER (WHERE e.direction='money_in'),0) AS inflow,
        coalesce(sum(e.amount) FILTER (WHERE e.direction='money_out'),0) AS outflow
 FROM treasury_entries e WHERE e.daily_ledger_id=d.id AND e.company_id=d.company_id
   AND e.branch_id=d.branch_id AND NOT e.is_voided AND e.approval_status IN ('posted','approved')
) m ON true
WHERE t.occurrences=1 AND t.branch_id=:branch AND t.loan_id=:loan AND t.amount=:amount
  AND t.direction='money_in' AND t.approval_status IN ('posted','approved') AND NOT t.is_voided
  AND t.payment_method='cash' AND d.business_date BETWEEN :posted AND :today
ORDER BY d.business_date
"""


def require(ok, detail):
    if not ok:
        raise HTTPException(409, detail)


def schedule(rows, balance, today):
    error = "Cannot reconcile the original instalments and loan snapshot."
    require(rows, error)
    try:
        original = rows[0]["original"]
        states = rows[0]["states"]
        saved = {s["id"]: s for s in states}
        require(len(saved) == len(states) == len(rows) and
                set(saved) == {str(i["id"]) for i in rows}, error)
        require(Decimal(original["balance"]) == balance and
                Decimal(original["total_repayable"]) - Decimal(original["amount_paid"]) == balance, error)
        result = []
        for i in rows:
            state = saved[str(i["id"])]
            if state["is_superseded"]:
                continue
            total = i["total_due"]
            due = total - Decimal(state["paid_amount"])
            require(total == i["principal_due"] + i["interest_due"] + i["fee_due"]
                    and 0 <= due <= total, error)
            result.append(dict(number=i["installment_number"], date=i["due_date"],
                               principal=i["principal_due"], interest=i["interest_due"],
                               fees=i["fee_due"], due=due,
                               late=max(0, (today-i["due_date"]).days) if due else 0))
        require(sum(i["due"] for i in result) == balance, error)
        return dict(status=original["status"], maturity=original["maturity_date"],
                    balance=balance, paid=original["amount_paid"], instalments=result,
                    overdue=sum(i["due"] for i in result if i["late"]))
    except (KeyError, TypeError, InvalidOperation, ValueError) as exc:
        raise HTTPException(409, error) from exc


def reconcile(days, amount, posted, today):
    require(days and days[0]["original_day"] and days[0]["business_date"] == posted,
            "A unique matching posted cash entry is required.")
    result = []
    previous = None
    delta = amount
    for d in days:
        day = d["business_date"]
        opening, incoming, outgoing = d["opened"], d["inflow"], d["outflow"]
        closing = opening + incoming - outgoing
        issues = []
        if previous and (day != previous["date"] + timedelta(days=1)
                         or d["carried"] != previous["carry"]):
            issues.append("Missing day or unmatched opening carry")
        if (opening, incoming, outgoing, closing) != (
                d["opening_balance"], d["total_money_in"], d["total_money_out"],
                d["expected_closing_balance"]):
            issues.append("Stored totals differ from posted entries")
        if issues:
            delta = None  # Do not invent subsequent balances across a discrepancy.
        declared = d["declared_closing_balance"]
        projected = closing - delta if delta is not None else None
        result.append(dict(date=day, status=d["status"], opening=d["opening_balance"],
                           new_opening=opening - (delta if previous else 0) if delta is not None else None,
                           incoming=d["total_money_in"], new_incoming=incoming - (amount if not previous else 0),
                           outgoing=outgoing, closing=d["expected_closing_balance"], projected=projected,
                           declared=declared, issues=issues))
        previous = dict(date=day, carry=declared if declared is not None else closing)
        if declared is not None and delta is not None:
            delta = 0  # A physical count is fixed. The variance changes instead.
    if previous["date"] != today:
        result[-1]["issues"].append("Cash book ends before the preview date")
    return result


def preview(db, company, row, today, independent):
    params = dict(company=company, branch=row["branch_id"], loan=row["loan_id"],
                  payment=row["payment_id"], quote=row["quote_id"], amount=row["amount"],
                  posted=row["posted"].date(), today=today)

    def read(sql):
        return db.execute(text(sql), params).mappings().all()

    amount = row["amount"]
    balance = row["balance_before"]
    require(amount > 0 and balance == amount + row["rebate"],
            "Only full settlements without additional credits are supported.")
    loan = schedule(read(SCHEDULE), balance, today)
    lines = read(JOURNAL)
    require(len({line["id"] for line in lines}) == 1 and
            sum(line["debit"] for line in lines) == sum(line["credit"] for line in lines) == amount,
            "A single balanced posted journal matching the payment is required.")
    days = reconcile(read(CASH), amount, params["posted"], today)
    warnings = []
    if not independent:
        warnings.append("Financial execution still requires independent review. Requester approval cannot post a reversal.")
    if days[0]["status"] not in ("open", "reopened"):
        warnings.append("The original branch day is locked. An authorised manager must reopen it before reversal.")
    if any(d["issues"] for d in days):
        warnings.append("Resolve cash book discrepancies before relying on the projected balances.")
    if any(d["opening"] < 0 for d in days):
        warnings.append("Existing negative opening balances require separate investigation.")
    return dict(as_of=today, loan=loan, days=days, warnings=warnings,
                journal=lines[0]["entry_number"], lines=[dict(line) for line in lines])
