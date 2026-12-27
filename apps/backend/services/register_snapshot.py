"""Validated, process-local reuse of the default register's serialized rows."""
from collections import OrderedDict
from datetime import date
from threading import Lock
from time import monotonic

from sqlalchemy import text

# Every input read by _client_read and _directory_summaries. Compare actual
# visible row versions, including deletes and non-maximal updates. Never use
# a TTL as evidence of freshness. No user input is interpolated into SQL.
_SOURCES = (
    ("company_borrower_accounts", "t.id IN (SELECT id FROM scope)"),
    ("borrowers", "t.id IN (SELECT borrower_id FROM scope)"),
    ("users", "t.id IN (SELECT user_id FROM people_scope)"),
    ("people", "t.user_id IN (SELECT user_id FROM people_scope)"),
    ("employer_groups", "t.id IN (SELECT employer_group_id FROM people_scope)"),
    ("borrower_bank_accounts", "t.borrower_id IN (SELECT borrower_id FROM scope)"),
    ("company_client_case_entries", "t.company_id = :company AND t.company_borrower_account_id IN (SELECT id FROM scope)"),
    ("client_company_loan", "t.id IN (SELECT id FROM loans)"),
    ("repayment_installments", "t.loan_id IN (SELECT id FROM loans)"),
)
_VERSION = text("""
WITH scope AS (
    SELECT id, borrower_id FROM company_borrower_accounts
    WHERE company_id = :company AND (CAST(:branch AS uuid) IS NULL OR branch_id = :branch)
), people_scope AS (
    SELECT user_id, employer_group_id FROM borrowers WHERE id IN (SELECT borrower_id FROM scope)
), loans AS (
    SELECT id FROM client_company_loan WHERE company_id = :company
    AND borrower_id IN (SELECT borrower_id FROM scope)
)
SELECT current_setting('transaction_isolation'), """ + ", ".join(
    f"(SELECT string_agg(t.xmin::text || '/' || t.ctid::text, ',' ORDER BY t.ctid) FROM {table} t WHERE {predicate})"
    for table, predicate in _SOURCES
))

_entries = OrderedDict()
_lock = Lock()
_MAX_BYTES = 2_000_000
_MAX_ENTRIES = 8
_LIFETIME = 120


def lookup(db, context, branch):
    if not db.info.get("register_snapshot") or not context.company_id:
        return None, None
    day = date.today()
    row = db.execute(_VERSION, {"company": context.company_id, "branch": branch}).one()
    if row[0] != "repeatable read":
        return None, None
    key = (context.company_id, context.branch_id, context.role.value, context.user.id, day)
    version = tuple(row[1:])
    with _lock:
        now = monotonic()
        for old in list(_entries):
            if _entries[old][0] <= now:
                del _entries[old]
        entry = _entries.get(key)
        if entry and entry[1] == version:
            return None, entry[2]
    return (key, version), None


def remember(ticket, body):
    key, version = ticket
    if sum(len(v or "") for v in version) + len(body) > _MAX_BYTES or date.today() != key[-1]:
        return
    with _lock:
        _entries[key] = (monotonic() + _LIFETIME, version, body)
        _entries.move_to_end(key)
        while len(_entries) > _MAX_ENTRIES:
            _entries.popitem(last=False)
