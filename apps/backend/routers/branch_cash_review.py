"""Only register evidence routes, without exposing legacy treasury mutations."""
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from core.access_control import TenantContext, get_tenant_context, require_tenant_roles
from database.session import get_db
from routers.expense_management import TREASURY_APPROVAL_ROLES, TREASURY_READ_ROLES, TREASURY_WRITE_ROLES
from services import branch_cash_review as cash_review

router = APIRouter(prefix="/expense-management", tags=["Branch cash review"])


@router.get("/cash-reconciliation/{branch_id}")
def cash_reconciliation(branch_id: UUID, db: Session = Depends(get_db),
                        context: TenantContext = Depends(get_tenant_context)):
    require_tenant_roles(context, TREASURY_READ_ROLES)
    return {
        **cash_review.report(db, context, branch_id),
        "can_capture": context.role in TREASURY_WRITE_ROLES,
        "can_review": context.role in TREASURY_APPROVAL_ROLES,
    }


@router.post("/cash-reconciliation/{branch_id}/evidence", status_code=201)
def capture_cash_evidence(branch_id: UUID, payload: cash_review.Evidence, db: Session = Depends(get_db),
                          context: TenantContext = Depends(get_tenant_context)):
    require_tenant_roles(context, TREASURY_WRITE_ROLES)
    return cash_review.capture(db, context, branch_id, payload)


@router.post("/cash-reconciliation/{branch_id}/evidence/{record_id}/review")
def check_cash_evidence(branch_id: UUID, record_id: UUID, payload: cash_review.Decision,
                        db: Session = Depends(get_db), context: TenantContext = Depends(get_tenant_context)):
    require_tenant_roles(context, TREASURY_APPROVAL_ROLES)
    return cash_review.review(db, context, branch_id, record_id, payload)


@router.get("/cash-reconciliation")
def cash_review_branch(db: Session = Depends(get_db), context: TenantContext = Depends(get_tenant_context)):
    if context.role not in TREASURY_READ_ROLES:
        return None
    return cash_review.configured_branch(db, context)
