"""Document rules shared by staff full assessments and quick requests."""
from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from core.access_control import COMPANY_MANAGEMENT_ROLES, LENDING_ROLES, assert_branch_scope, require_tenant_roles
from database.models.company_client import CompanyBorrowerAccount
from database.models.file_management import ManagedFile


class IdentityReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_id: UUID
    expires_on: date | None = None
    non_expiring: bool = False


def _account(db, context, borrower_id, *, lock):
    require_tenant_roles(context, LENDING_ROLES)
    query = db.query(CompanyBorrowerAccount).filter_by(
        company_id=context.company_id, borrower_id=borrower_id, status="active",
    )
    account = (query.with_for_update() if lock else query).first()
    if not account:
        raise HTTPException(404, "Active client account not found")
    assert_branch_scope(context, account.branch_id)
    return account


def _available(db, account, context, *, lock=False, exclude=None):
    # A registration file can serve the next new loan once. Previous submissions
    # invalidate leftover income uploads. Top-ups do not move this cutoff.
    sql = """
        SELECT f.id, f.original_name, f.category, f.linked_entity_type, f.checksum_sha256,
               r.expires_on, r.non_expiring, f.created_at
        FROM managed_files f
        LEFT JOIN client_identity_reviews r
          ON r.account_id = :account AND r.checksum = f.checksum_sha256
        WHERE f.company_id = :company
          AND (f.branch_id IS NULL OR f.branch_id = :branch OR :manager)
          AND ((f.linked_entity_type = 'company_borrower_account'
                AND f.linked_entity_id = :account_key AND f.category IN
                ('borrower_national_id','borrower_passport','borrower_payslip','borrower_bank_statement'))
               OR (f.linked_entity_type = 'borrower_evaluation'
                   AND f.linked_entity_id = :borrower_key AND f.category = 'borrower_identity'))
          AND NOT EXISTS (SELECT 1 FROM loan_document_decisions rejected
                          WHERE rejected.account_id = :account AND rejected.checksum = f.checksum_sha256
                            AND rejected.decision = 'rejected')
          AND f.is_confidential AND NOT f.is_deleted AND f.scan_status IN ('validated','clean')
          AND f.size_bytes > 0 AND f.mime_type IN ('application/pdf','image/jpeg','image/png','image/webp')
          AND (f.category NOT IN ('borrower_payslip','borrower_bank_statement') OR (
              NOT EXISTS (SELECT 1 FROM loan_application_documents d
                          WHERE d.account_id = :account AND d.checksum = f.checksum_sha256)
              AND NOT EXISTS (SELECT 1 FROM direct_loan_applications a
                  WHERE a.company_id = :company AND a.borrower_id = :borrower
                    AND a.id IS DISTINCT FROM :exclude AND a.application_type = 'new_loan' AND a.submitted_at >= f.created_at)
          ))
        ORDER BY f.created_at DESC, f.id DESC
    """
    if lock:
        sql += " FOR UPDATE OF f"
    return db.execute(text(sql), dict(
        exclude=exclude, company=account.company_id, branch=account.branch_id, account=account.id,
        manager=bool(context.is_platform_admin or (context.staff and context.staff.role in COMPANY_MANAGEMENT_ROLES)), account_key=str(account.id), borrower=account.borrower_id,
        borrower_key=str(account.borrower_id),
    )).mappings().all()


def _kind(row):
    return {"borrower_payslip": "payslip", "borrower_bank_statement": "bank_statement"}.get(row.category, "identity")


def _state(row, today):
    if _kind(row) != "identity" or row.non_expiring:
        return "ready"
    if row.expires_on is None:
        return "review"
    return "expired" if row.expires_on < today else "ready"


def _today():
    return datetime.now(ZoneInfo("Africa/Maseru")).date()


def checklist(db, context, borrower_id):
    account = _account(db, context, borrower_id, lock=False)
    today = _today()
    files = _available(db, account, context)
    return dict(account_id=account.id, today=today, files=[
        dict(id=f.id, name=f.original_name, kind=_kind(f), state=_state(f, today),
             uploaded_at=f.created_at, expires_on=f.expires_on, non_expiring=f.non_expiring,
             evaluation=f.linked_entity_type == "borrower_evaluation")
        for f in files
    ])


def review_identity(db, context, borrower_id, review):
    if review.non_expiring != (review.expires_on is None):
        raise HTTPException(422, "Enter the expiry date or mark the document non-expiring.")
    account = _account(db, context, borrower_id, lock=True)
    file = next((f for f in _available(db, account, context, lock=True)
                 if f.id == review.file_id and _kind(f) == "identity"), None)
    if not file:
        raise HTTPException(404, "Identity file not found")
    if _state(file, _today()) != "review":
        raise HTTPException(409, "This file has already been reviewed. Refresh the documents.")
    db.execute(text("""
        INSERT INTO client_identity_reviews
        (account_id, checksum, file_id, expires_on, non_expiring, reviewed_by)
        VALUES (:account, :checksum, :file, :expires, :permanent, :actor)
    """), dict(account=account.id, checksum=file.checksum_sha256, file=file.id,
               expires=review.expires_on, permanent=review.non_expiring, actor=context.user.id))
    db.commit()
    return {"state": "expired" if review.expires_on and review.expires_on < _today() else "ready"}


def _validate(files, documents, today):
    available = {f.id: f for f in files}
    selected = {}
    for kind, label in (("payslip", "a fresh payslip"), ("bank_statement", "a fresh bank statement"),
                        ("identity", "a reviewed, valid national ID or passport")):
        file = available.get(getattr(documents, kind, None))
        if not file or _kind(file) != kind or _state(file, today) != "ready":
            raise HTTPException(409, f"This loan requires {label}. Refresh the document list.")
        selected[kind] = file
    if len({f.checksum_sha256 for f in selected.values()}) != 3:
        raise HTTPException(409, "Use three different files for the loan documents.")
    return selected


def attach_documents(db, context, application, documents, *, account_id=None):
    account = _account(db, context, application.borrower_id, lock=True)
    if (account.company_id != application.company_id
            or (account_id is not None and account.id != account_id)):
        raise HTTPException(409, "Loan and client account do not match")
    db.flush()
    files = _available(db, account, context, lock=True, exclude=application.id)
    selected = _validate(files, documents, _today())
    db.execute(text("""
        INSERT INTO loan_application_documents
        (application_id, account_id, kind, file_id, checksum, attached_by)
        VALUES (:application, :account, :kind, :file, :checksum, :actor)
    """), [dict(application=application.id, account=account.id, kind=kind, file=f.id,
                checksum=f.checksum_sha256, actor=context.user.id) for kind, f in selected.items()])


def approval_documents(db, application, context, *, lock=False):
    """Read only the file IDs captured at submission, never the current checklist."""
    links = db.execute(text("""
        SELECT d.kind, d.file_id, d.checksum, d.account_id, d.attached_at, d.attached_by,
               v.decision, v.reason, v.reviewed_at, v.reviewed_by,
               COALESCE((
                   SELECT initial.attached_by FROM (
                       SELECT attached_at, attached_by FROM loan_document_decisions
                       WHERE application_id=d.application_id AND account_id=d.account_id
                       UNION ALL
                       SELECT attached_at, attached_by FROM loan_application_documents
                       WHERE application_id=d.application_id AND account_id=d.account_id
                   ) initial ORDER BY initial.attached_at LIMIT 1
               ), d.attached_by) AS original_attached_by,
               c.branch_id, r.expires_on, r.non_expiring
        FROM loan_application_documents d
        JOIN company_borrower_accounts c ON c.id = d.account_id
        LEFT JOIN loan_document_decisions v
          ON v.application_id = d.application_id AND v.kind = d.kind AND v.account_id = d.account_id
             AND v.file_id = d.file_id AND v.checksum = d.checksum
        LEFT JOIN client_identity_reviews r
          ON d.kind = 'identity' AND r.account_id = c.id AND r.checksum = d.checksum
        WHERE d.application_id = :application AND c.company_id = :company
          AND c.borrower_id = :borrower
        ORDER BY d.kind
    """), dict(application=application.id, company=context.company_id,
               borrower=application.borrower_id)).mappings().all()
    if not links:
        return []
    for link in links:
        assert_branch_scope(context, link.branch_id)
    query = db.query(ManagedFile).filter(
        ManagedFile.id.in_([link.file_id for link in links]),
        ManagedFile.company_id == context.company_id,
        ManagedFile.is_confidential.is_(True),
        ManagedFile.is_deleted.is_(False),
        ManagedFile.scan_status.in_(["validated", "clean"]),
        ManagedFile.mime_type.in_(["application/pdf", "image/jpeg", "image/png", "image/webp"]),
    )
    files = (query.order_by(ManagedFile.id).with_for_update() if lock else query).all()
    by_id = {file.id: file for file in files}
    results = []
    for link in links:
        file = by_id.get(link.file_id)
        if file and file.branch_id is not None:
            assert_branch_scope(context, file.branch_id)
        if file and (file.checksum_sha256 != link.checksum or not _matches_attachment(
                file, link, application.borrower_id)):
            file = None
        results.append((link, file))
    return results


def _matches_attachment(file, link, borrower_id):
    if file.linked_entity_type == "borrower_evaluation":
        return (link.kind == "identity" and file.category == "borrower_identity"
                and file.linked_entity_id == str(borrower_id))
    if file.linked_entity_type != "company_borrower_account" or file.linked_entity_id != str(link.account_id):
        return False
    return file.category in {
        "identity": {"borrower_national_id", "borrower_passport"},
        "payslip": {"borrower_payslip"},
        "bank_statement": {"borrower_bank_statement"},
    }.get(link.kind, set())
