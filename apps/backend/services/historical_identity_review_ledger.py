"""Offline review ledger schema and append operation.

Use only an isolated review database for this draft. No migration, route,
production authorization, evidence verification or financial record mutation
is provided here. A trusted transactional authorization/evidence adapter is
required before exposing this operation.
"""
from sqlalchemy import (
    MetaData, Table, Column, String, DateTime, Uuid, CheckConstraint,
    UniqueConstraint, insert, select, func,
)
from sqlalchemy.engine import Connection
from uuid import UUID

from services.historical_identity_review_decision import (
    HistoricalReviewDecision, validate_review_decision,
)

metadata = MetaData()
ledger = Table(
    "historical_identity_review_decisions", metadata,
    Column("decision_id", Uuid, primary_key=True),
    Column("company_id", Uuid, nullable=False),
    Column("case_ref", Uuid, nullable=False),
    Column("evidence_ref", Uuid, nullable=False),
    Column("reviewer_ref", Uuid, nullable=False),
    Column("disposition", String(40), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    UniqueConstraint("company_id", "case_ref", "evidence_ref", "reviewer_ref",
                     name="uq_historical_review_evidence_reviewer"),
    CheckConstraint(
        "disposition IN ('legitimate_historical_match', 'requires_linkage_review', "
        "'requires_identity_review', 'insufficient_evidence')",
        name="ck_historical_review_disposition",
    ),
)


def append_offline_decision(
    conn: Connection, *, decision_id: UUID, company_id: UUID,
    proposal: HistoricalReviewDecision,
) -> UUID:
    """Append a proposal to a disposable ledger; caller owns commit/rollback.

    This deliberately does not attest that a proposal is authorized or true.
    Reusing an identifier with different content fails at the database.
    """
    if conn.dialect.name != "sqlite":
        raise RuntimeError("Offline SQLite rehearsal only")
    if not conn.in_transaction():
        raise RuntimeError("Caller transaction required")
    if any(type(v) is not UUID or not v.int for v in (decision_id, company_id)):
        raise ValueError("Nonzero decision and company UUIDs required")
    if type(proposal) is not HistoricalReviewDecision:
        raise ValueError("Validated proposal required")
    if any(v is not False for v in (
        proposal.registration_enabled, proposal.automatic_repair_allowed,
        proposal.authorizes_release,
    )):
        raise ValueError("Activation and repair are forbidden")
    checked = validate_review_decision(
        case_ref=proposal.case_ref, evidence_ref=proposal.evidence_ref,
        reviewer_ref=proposal.reviewer_ref, disposition=proposal.disposition,
    )
    conn.execute(insert(ledger).values(
        decision_id=decision_id, company_id=company_id,
        case_ref=checked.case_ref, evidence_ref=checked.evidence_ref,
        reviewer_ref=checked.reviewer_ref, disposition=checked.disposition.value,
    ))
    return decision_id
