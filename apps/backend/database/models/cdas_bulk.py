from sqlalchemy import Column, ForeignKey, String, CheckConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from database.base import Base


class CdasBulkDraft(Base):
    """Immutable candidate snapshot; never an authorization to query CDAS."""
    __tablename__ = "cdas_bulk_drafts"
    __table_args__ = (
        CheckConstraint("jsonb_typeof(items) = 'array' AND jsonb_array_length(items) BETWEEN 1 AND 500", name="ck_cdas_bulk_draft_size"),
    )
    company_id = Column(UUID(as_uuid=True), ForeignKey("loan_companies.id"), nullable=False, index=True)
    branch_id = Column(UUID(as_uuid=True), ForeignKey("company_branches.id"), nullable=True)
    actor_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    environment = Column(String(10), nullable=False)
    items = Column(JSONB, nullable=False)


class CdasBulkConsent(Base):
    """Immutable submission and independent decision events; no provider calls."""
    __tablename__ = "cdas_bulk_consents"
    company_id = Column(UUID(as_uuid=True), ForeignKey("loan_companies.id"), nullable=False, index=True)
    branch_id = Column(UUID(as_uuid=True), ForeignKey("company_branches.id"), nullable=True)
    draft_id = Column(UUID(as_uuid=True), ForeignKey("cdas_bulk_drafts.id"), nullable=False)
    account_id = Column(UUID(as_uuid=True), ForeignKey("company_borrower_accounts.id"), nullable=False)
    actor_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    evidence = Column(JSONB, nullable=False)
