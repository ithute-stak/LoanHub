"""Read-only discovery for controlled bulk CDAS affordability assessments."""
from sqlalchemy import and_, func
from sqlalchemy.orm import Session

from database.models.company_client import CompanyBorrowerAccount
from database.models.lending_operations import CDASPayrollProfile

REQUESTS_PER_FULL_REPORT = 3
REQUEST_RESERVE = 20


def planned_capacity(remaining: int, candidates: int) -> int:
    """Planning ceiling only; authentication/retries may consume extra requests."""
    return min(max(candidates, 0), max(remaining - REQUEST_RESERVE, 0) // REQUESTS_PER_FULL_REPORT)


def discover_candidates(db: Session, *, company_id, branch_id, page: int, page_size: int, account_ids=None, unique_only=False):
    account = CompanyBorrowerAccount
    profile = CDASPayrollProfile
    # Match payroll identity within the same company, including duplicate detection
    # across all branches (not merely the currently visible page).
    normalized = func.lower(func.trim(profile.employee_number))
    counts = (
        db.query(normalized.label("employee_key"), func.count(profile.id).label("matches"))
        .filter(profile.company_id == company_id, func.trim(profile.employee_number) != "")
        .group_by(normalized).subquery()
    )
    query = (
        db.query(account.id, account.account_reference, profile.employee_number,
                 profile.verified, counts.c.matches)
        .join(profile, and_(profile.company_id == account.company_id,
                            profile.borrower_id == account.borrower_id))
        .join(counts, counts.c.employee_key == normalized)
        .filter(account.company_id == company_id, profile.company_id == company_id,
                account.status == "active", profile.employment_status == "active",
                func.trim(profile.employee_number) != "",
                profile.branch_id.is_not_distinct_from(account.branch_id))
    )
    if branch_id is not None:
        query = query.filter(account.branch_id == branch_id)
    if account_ids is not None:
        query = query.filter(account.id.in_(account_ids))
    if unique_only:
        query = query.filter(counts.c.matches == 1)
    total = query.count()
    unique_count = query.filter(counts.c.matches == 1).count()
    rows = query.order_by(account.account_reference, account.id).offset((page - 1) * page_size).limit(page_size).all()
    return {
        "total": total, "unique_candidates": unique_count, "duplicate_candidates": total - unique_count,
        "page": page, "page_size": page_size,
        "items": [{
            "account_id": str(row.id), "account_reference": row.account_reference,
            "employee_number": row.employee_number, "verified": bool(row.verified),
            "status": "duplicate_employee_number" if row.matches > 1 else "requires_consent_review",
        } for row in rows],
    }
