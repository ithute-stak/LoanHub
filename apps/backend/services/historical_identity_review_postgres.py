"""Disposable PostgreSQL rehearsal for append-only review proposals.

No production migration or route. The isolated schema and explicit sandbox
acknowledgment are required; never use a production database.
"""
import re
from uuid import UUID

from sqlalchemy import insert, text
from sqlalchemy.engine import Connection

from services.historical_identity_review_ledger import ledger
from services.historical_identity_review_decision import (
    HistoricalReviewDecision, validate_review_decision,
)

ACK = "isolated_disposable_database"


def _guard(conn: Connection, schema: str, acknowledgment: str) -> None:
    if (acknowledgment != ACK or conn.dialect.name != "postgresql"
            or not conn.in_transaction()
            or not re.fullmatch(r"review_ledger_[0-9a-f]{32}", schema)):
        raise RuntimeError("Disposable PostgreSQL review transaction required")
    if not conn.execute(text("SELECT current_database()")).scalar_one().endswith("_sandbox"):
        raise RuntimeError("Disposable PostgreSQL database required")


def install_sandbox_ledger(conn: Connection, *, schema: str, acknowledgment: str) -> None:
    _guard(conn, schema, acknowledgment)
    conn.execute(text(f"CREATE SCHEMA {schema}"))
    scoped = conn.execution_options(schema_translate_map={None: schema})
    ledger.create(scoped)
    conn.execute(text(f"""
        CREATE FUNCTION {schema}.reject_ledger_change() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Review history is append-only' USING ERRCODE = '55000';
        END;
        $$
    """))
    conn.execute(text(f"""
        CREATE TRIGGER preserve_review_history
        BEFORE UPDATE OR DELETE OR TRUNCATE ON {schema}.historical_identity_review_decisions
        FOR EACH STATEMENT EXECUTE FUNCTION {schema}.reject_ledger_change()
    """))


def append_sandbox_proposal(
    conn: Connection, *, schema: str, acknowledgment: str,
    decision_id: UUID, company_id: UUID, proposal: HistoricalReviewDecision,
) -> UUID:
    _guard(conn, schema, acknowledgment)
    if any(type(v) is not UUID or not v.int for v in (decision_id, company_id)):
        raise ValueError("Nonzero decision and company UUIDs required")
    if type(proposal) is not HistoricalReviewDecision or any(v is not False for v in (
        proposal.registration_enabled, proposal.automatic_repair_allowed, proposal.authorizes_release,
    )):
        raise ValueError("Nonactivating proposal required")
    checked = validate_review_decision(
        case_ref=proposal.case_ref, evidence_ref=proposal.evidence_ref,
        reviewer_ref=proposal.reviewer_ref, disposition=proposal.disposition,
    )
    conn.execution_options(schema_translate_map={None: schema}).execute(
        insert(ledger).values(
            decision_id=decision_id, company_id=company_id,
            case_ref=checked.case_ref, evidence_ref=checked.evidence_ref,
            reviewer_ref=checked.reviewer_ref, disposition=checked.disposition.value,
        )
    )
    return decision_id
