"""Stage a staff contact edit in the calling loan transaction."""
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from core.access_control import LENDING_ROLES, TenantContext, assert_branch_scope, require_tenant_roles
from database.models.audit_log import AuditLog
from database.models.company_client import CompanyBorrowerAccount
from database.schemas.company_clients import ClientNextOfKin, LoanKinChange


def contact_fields(contact: ClientNextOfKin | None) -> dict:
    values = contact.model_dump(exclude_none=True) if contact else {}
    if not values.get("address"):
        values.pop("address", None)
    return values


def stage_loan_contact(
    db: Session, context: TenantContext, borrower_id: UUID, change: LoanKinChange,
    *, account_id: UUID | None = None,
) -> None:
    require_tenant_roles(context, LENDING_ROLES)
    account = db.query(CompanyBorrowerAccount).filter_by(
        company_id=context.company_id, borrower_id=borrower_id, status="active",
    ).populate_existing().with_for_update().first()
    if not account or (account_id is not None and account.id != account_id):
        raise HTTPException(404, "Active client account not found")
    assert_branch_scope(context, account.branch_id)
    previous = account.next_of_kin or {}
    updated = contact_fields(change.contact)
    if previous == updated:
        return
    if previous != contact_fields(change.expected):
        raise HTTPException(409, "Next of kin changed on the client profile. Reload and review before saving.")
    fields = sorted(k for k in previous.keys() | updated.keys() if previous.get(k) != updated.get(k))
    account.next_of_kin = updated
    db.add(AuditLog(
        user_id=context.user.id, company_id=context.company_id, branch_id=account.branch_id,
        action="company_client.profile_updated", table_name="company_borrower_accounts",
        entity_type="company_client_profile", record_id=account.id,
        description="Staff updated next of kin during a new loan application.",
        actor_role=context.role.value, severity="info", status="success",
        before_data={"next_of_kin": {"present": bool(previous)}},
        after_data={"next_of_kin": {"present": True, "fields": fields}},
        changed_fields=["next_of_kin"], event_data={"borrower_id": str(borrower_id)},
    ))
