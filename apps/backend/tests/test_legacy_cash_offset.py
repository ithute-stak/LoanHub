"""Exercise the actual exception query against temporary PostgreSQL tables."""
import os

import pytest
from sqlalchemy import create_engine, text

from services.branch_cash_review import EXCEPTIONS


@pytest.mark.parametrize("change", [
    "exact", "absent", "partial", "other_branch", "other_company", "wrong_account",
    "wrong_reference", "draft", "future", "unrelated",
])
def test_only_matching_posted_legacy_offset_clears_flag(change):
    url = os.getenv("LOANHUB_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Disposable PostgreSQL required")
    assert url.startswith(("postgresql://", "postgresql+psycopg2://", "postgresql+psycopg://"))
    with create_engine(url).begin() as db:
        db.execute(text("SET LOCAL search_path TO pg_temp"))
        def run(stmt):
            db.execute(text(stmt))

        run("create temporary table treasury_entries (payment_transaction_id text, daily_ledger_id int, company_id int, "
            "branch_id int, is_voided boolean, direction text, amount numeric, payment_method text, approval_status text) on commit drop")
        run("create temporary table branch_daily_ledgers (id int, company_id int, branch_id int, business_date date) on commit drop")
        run("create temporary table journal_entries (id int primary key, company_id int, branch_id int, entry_number text, "
            "entry_date date, reference_type text, reference_id text, status text) on commit drop")
        run("create temporary table journal_lines (journal_entry_id int, account_id int, debit numeric, credit numeric) on commit drop")
        run("create temporary table accounting_accounts (id int, company_id int, code text) on commit drop")
        run("insert into accounting_accounts values (1,1,'1000'),(2,1,'2990'),(3,1,'3000')")
        run("insert into journal_entries values (1,1,2,'J1','2025-01-01','legacy_folio_receipt','TEST','posted')")
        run("insert into journal_lines values (1,1,10,0),(1,2,0,10)")
        run("insert into journal_entries values (2,1,2,'J2','2025-01-02','accounting_reversal',"
            "'reversal:legacy_folio_receipt:TEST','posted')")
        run("insert into journal_lines values (2,1,0,10),(2,2,10,0)")
        if change == "absent":
            run("delete from journal_entries where id=2")
        if change == "partial":
            run("update journal_lines set debit=debit/2, credit=credit/2 where journal_entry_id=2")
        if change == "wrong_account":
            run("update journal_lines set account_id=3 where journal_entry_id=2 and account_id=2")
        updates = {
            "other_branch": "branch_id=3", "other_company": "company_id=4",
            "wrong_reference": "reference_id='reversal:legacy_folio_receipt:OTHER'",
            "draft": "status='draft'", "future": "entry_date='2025-01-04'",
            "unrelated": "reference_type='manual'",
        }
        if change in updates:
            run("update journal_entries set " + updates[change] + " where id=2")
        rows = db.execute(EXCEPTIONS, dict(company=1, branch=2, today="2025-01-03")).all()
        assert [r.journal for r in rows] == ([] if change == "exact" else ["J1"])
