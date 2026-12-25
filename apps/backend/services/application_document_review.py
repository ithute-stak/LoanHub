"""Document-specific decisions. Callers lock the application before any change."""
import logging
from datetime import date
from typing import Literal
from uuid import UUID

from fastapi import HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from services.file_service import read_file_bytes, save_upload
from services.loan_document_notifications import notify_rejection, notify_correction
from services.new_loan_documents import _account, _today, approval_documents
from services.object_storage_service import get_storage


KINDS = {"payslip", "bank_statement", "identity"}


class DocumentDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    decision: Literal["verified", "rejected"]
    reason: str | None = Field(default=None, max_length=1000)


_REGISTRATION_FORMATS = {
    "pdf": (b"%PDF-", "application/pdf"),
    "jpg": (b"\xff\xd8\xff", "image/jpeg"),
    "jpeg": (b"\xff\xd8\xff", "image/jpeg"),
    "png": (b"\x89PNG\r\n\x1a\n", "image/png"),
}


async def check_document(file: UploadFile) -> None:
    extension = (file.filename or "").lower().rpartition(".")[2]
    expected = _REGISTRATION_FORMATS.get(extension)
    header = await file.read(8)
    await file.seek(0)
    if (not expected or not header.startswith(expected[0])
            or file.content_type not in (expected[1], "application/octet-stream", None, "")):
        raise HTTPException(415, "Choose a PDF, JPG or PNG matching its file extension.")


def require_pending(application):
    if (application.application_type == "top_up" or application.loan_id
            or application.status not in {"submitted", "under_review"}):
        raise HTTPException(409, "Only pending new loans accept document changes.")


def status_for(link, file):
    if link.decision == "rejected":
        return "rejected"
    if not file:
        return "unavailable"
    if link.kind == "identity" and not link.non_expiring and (
            not link.expires_on or link.expires_on < _today()):
        return "expired"
    return link.decision or "pending"


def require_verified(db, application, context):
    if application.application_type == "top_up":
        return
    docs = approval_documents(db, application, context, lock=True)
    verified = {link.kind for link, file in docs if status_for(link, file) == "verified"}
    if verified != KINDS:
        raise HTTPException(409, "Verify the current payslip, bank statement and ID or passport before approval.")


def decide(db, application, context, file_id, payload):
    require_pending(application)
    reason = (payload.reason or "").strip()
    if payload.decision == "rejected" and len(reason) < 3:
        raise HTTPException(422, "Explain what staff need to correct (at least three characters).")
    for link, file in approval_documents(db, application, context, lock=True):
        if link.file_id != file_id:
            continue
        if link.decision:
            raise HTTPException(409, "This document was already reviewed. Refresh the application.")
        if payload.decision == "verified":
            if status_for(link, file) != "pending":
                raise HTTPException(409, "A valid, available document is required.")
            read_file_bytes(file)
        db.execute(text("""
            INSERT INTO loan_document_decisions
                (application_id, account_id, kind, file_id, checksum, attached_by, attached_at,
                 decision, reason, reviewed_by, reviewer_role)
            VALUES (:application, :account, :kind, :file, :checksum, :uploader, :attached,
                    :decision, :reason, :reviewer, :role)
        """), dict(application=application.id, account=link.account_id, kind=link.kind,
                   file=file_id, checksum=link.checksum, uploader=link.attached_by,
                   attached=link.attached_at, decision=payload.decision,
                   reason=reason if payload.decision == "rejected" else None,
                   reviewer=context.user.id, role=context.role.value))
        if payload.decision == "rejected":
            notify_rejection(db, application, link, context.user.id, reason)
        db.commit()
        return {"decision": payload.decision}
    raise HTTPException(409, "This file is no longer attached. Refresh the application.")


def _attach(db, app, account, context, kind, record, previous, expires_on, non_expiring):
    params = dict(account=account.id, application=app.id, kind=kind, file=record.id,
                  checksum=record.checksum_sha256, actor=context.user.id, previous=previous)
    duplicate = db.execute(text("""
        SELECT 1 FROM loan_document_decisions
        WHERE account_id=:account AND checksum=:checksum AND decision='rejected'
        UNION ALL
        SELECT 1 FROM loan_application_documents
        WHERE account_id=:account AND checksum=:checksum
          AND (application_id=:application OR kind <> 'identity' OR :kind <> 'identity')
    """), params).first()
    if duplicate:
        raise HTTPException(409, "This file was rejected or already used. Upload a different document.")
    if kind == "identity":
        db.execute(text("""
            INSERT INTO client_identity_reviews
            (account_id, checksum, file_id, expires_on, non_expiring, reviewed_by)
            VALUES (:account, :checksum, :file, :expiry, :permanent, :actor)
            ON CONFLICT (account_id, checksum) DO NOTHING
        """), {**params, "expiry": expires_on, "permanent": non_expiring})
        existing = db.execute(text("""
            SELECT expires_on, non_expiring FROM client_identity_reviews
            WHERE account_id=:account AND checksum=:checksum
        """), params).one()
        if existing.expires_on != expires_on or existing.non_expiring != non_expiring:
            raise HTTPException(409, "This ID has a different recorded expiry. Check the original document.")
    if previous:
        changed = db.execute(text("""
            UPDATE loan_application_documents SET file_id=:file, checksum=:checksum,
                attached_by=:actor, attached_at=clock_timestamp()
            WHERE application_id=:application AND account_id=:account AND kind=:kind AND file_id=:previous
        """), params)
        if changed.rowcount != 1:
            raise HTTPException(409, "The attachment changed. Refresh and try again.")
    else:
        db.execute(text("""
            INSERT INTO loan_application_documents
            (application_id, account_id, kind, file_id, checksum, attached_by)
            VALUES (:application, :account, :kind, :file, :checksum, :actor)
        """), params)


async def supply_document(db, app, context, kind: str, file: UploadFile, previous: UUID | None,
                          identity_type: str, expires_on: date | None, non_expiring: bool):
    require_pending(app)
    if kind not in KINDS:
        raise HTTPException(422, "Unknown document type.")
    if kind == "identity" and (identity_type not in {"national_id", "passport"}
                               or non_expiring != (expires_on is None)
                               or (expires_on and expires_on < _today())):
        raise HTTPException(422, "Choose ID or passport and provide a valid expiry or mark it non-expiring.")
    await check_document(file)
    account = _account(db, context, app.borrower_id, lock=True)
    docs = approval_documents(db, app, context, lock=True)
    current = next(((link, f) for link, f in docs if link.kind == kind), None)
    if current:
        if (current[0].account_id != account.id or current[0].file_id != previous
                or status_for(*current) not in {"rejected", "expired", "unavailable"}):
            raise HTTPException(409, "Only the current rejected, expired or unavailable file can be replaced.")
    elif previous is not None:
        raise HTTPException(409, "The attachment changed. Refresh the application.")
    staged = []
    try:
        record = await save_upload(
            db, file, context, category="borrower_" + (identity_type if kind == "identity" else kind),
            visibility="private", is_confidential=True, linked_entity_type="company_borrower_account",
            linked_entity_id=str(account.id), company_id=context.company_id, branch_id=account.branch_id,
            staged_keys=staged,
        )
        _attach(db, app, account, context, kind, record, previous, expires_on, non_expiring)
        if current and current[0].decision == "rejected":
            notify_correction(db, app, current[0], context.user.id, record.id)
        db.flush()
    except BaseException:
        db.rollback()
        for key in staged:
            try:
                get_storage().delete(key)
            except Exception:
                logging.getLogger(__name__).exception("Could not clean up staged replacement")
        raise
    db.commit()
    return {"status": "pending"}
