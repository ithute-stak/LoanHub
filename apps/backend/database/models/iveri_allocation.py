"""Rehearsal allocation records, never payment transactions."""
from sqlalchemy import Column, String, BigInteger, DateTime, CheckConstraint, ForeignKeyConstraint, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from database.base import Base


class IVeriAllocationReservation(Base):
    __tablename__ = "iveri_allocation_reservations"
    company_id = Column(UUID(as_uuid=True), nullable=False)
    loan_id = Column(UUID(as_uuid=True), nullable=False)
    draft_id = Column(UUID(as_uuid=True), nullable=False)
    reference = Column(String(64), nullable=False)
    fingerprint = Column(String(64), nullable=False)
    amount_minor = Column(BigInteger, nullable=False)
    observed_balance_minor = Column(BigInteger, nullable=False)
    state = Column(String(16), nullable=False, default="blocked")
    expires_at = Column(DateTime(timezone=True), nullable=True)
    released_at = Column(DateTime(timezone=True), nullable=True)
    __table_args__ = (
        ForeignKeyConstraint(["loan_id","company_id"],["client_company_loan.id","client_company_loan.company_id"],ondelete="RESTRICT",name="fk_iveri_allocation_loan_company"),
        UniqueConstraint("draft_id",name="uq_iveri_allocation_draft"),
        UniqueConstraint("company_id","reference",name="uq_iveri_allocation_reference"),
        CheckConstraint("amount_minor > 0 AND observed_balance_minor >= amount_minor",name="ck_iveri_allocation_amount"),
        CheckConstraint("state IN ('blocked','cancelled','expired')",name="ck_iveri_allocation_state"),
        CheckConstraint("(state = 'blocked' AND released_at IS NULL) OR (state = 'cancelled' AND released_at IS NOT NULL) OR (state = 'expired' AND expires_at IS NOT NULL AND released_at >= expires_at AND released_at IS NOT NULL)",name="ck_iveri_allocation_release"),
    )
