"""Private, transactional alerts for a single application and document revision."""
from sqlalchemy import or_

from core.access_control import COMPANY_MANAGEMENT_ROLES, LENDING_ROLES
from database.models.company_staff import CompanyStaff
from database.models.enums import NotificationType, UserRole
from database.models.notification import Notification
from database.models.user import User
from database.schemas.notification import NotificationRead


LABELS = {
    "payslip": "Payslip",
    "bank_statement": "Bank statement",
    "identity": "ID or passport",
}
REVIEWERS = COMPANY_MANAGEMENT_ROLES | {UserRole.BRANCH_MANAGER}


def _eligible(db, app, link, recipient, roles):
    if not recipient:
        return False
    # The same active membership must cover both the application and the client.
    staff = db.query(CompanyStaff.id).join(User, User.id == CompanyStaff.user_id).filter(
        CompanyStaff.company_id == app.company_id,
        CompanyStaff.user_id == recipient,
        CompanyStaff.is_active.is_(True),
        User.is_active.is_(True),
        CompanyStaff.role.in_(roles),
    )
    for branch in (app.branch_id, link.branch_id):
        staff = staff.filter(or_(
            CompanyStaff.role.in_(COMPANY_MANAGEMENT_ROLES),
            CompanyStaff.branch_id.is_(None),
            CompanyStaff.branch_id == branch,
        ))
    return staff.first() is not None


def _stage(db, app, link, actor, recipient, file_id, *, reason=None):
    rejected = reason is not None
    if not _eligible(db, app, link, recipient, LENDING_ROLES if rejected else REVIEWERS):
        return
    label = LABELS[link.kind]
    event = "loan.document.rejected" if rejected else "loan.document.corrected"
    ref = app.application_reference
    message = (
        f"{ref} · {label} rejected. Reason: {reason}\nUpload a corrected document for review."
        if rejected else
        f"{ref} · {label} replaced. Open the application to review the corrected document."
    )
    row = Notification(
        user_id=recipient, actor_user_id=actor, company_id=app.company_id, branch_id=app.branch_id,
        notification_type=NotificationType.LOAN_REQUEST, priority="high",
        title=f"{label} rejected" if rejected else f"{label} ready for review",
        message=message, event_type=event, action="view", entity_type="direct_loan_applications",
        entity_id=str(app.id), action_url=f"/company/marketplace?workspace=applications&application={app.id}",
        icon="triangle-alert" if rejected else "clipboard-check",
        data={"document_kind": link.kind, "application_reference": ref},
        deduplication_key=f"{event}:{app.id}:{link.kind}:{file_id}",
    )
    # The caller holds the application lock. A repeat decision or a stale
    # replacement cannot reach this point. Rollback discards the row and event.
    db.add(row)
    db.flush()
    payload = NotificationRead.model_validate(row).model_dump(mode="json")
    db.info.setdefault("loanhub_realtime_payloads", []).append(
        {"type": "NOTIFICATION_CREATED", **payload}
    )


def notify_rejection(db, app, link, actor, reason):
    # Full assessment drafts can be submitted by someone other than the creator.
    # The first attached_by is retained in decision history across replacements.
    # Quick requests are submitted at creation, including legacy requests that
    # received their first attachments after submission.
    recipient = (link.original_attached_by if app.channel == "credit_origination"
                 else app.captured_by_user_id)
    _stage(db, app, link, actor, recipient, link.file_id, reason=reason)


def notify_correction(db, app, link, actor, new_file_id):
    _stage(db, app, link, actor, link.reviewed_by, new_file_id)
