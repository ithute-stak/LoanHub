from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select, func
from sqlalchemy.exc import IntegrityError

from services.historical_identity_review_decision import (
    ReviewDisposition, validate_review_decision,
)
from services.historical_identity_review_ledger import (
    append_offline_decision, ledger, metadata,
)


def fixture():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    proposal = validate_review_decision(
        case_ref=uuid4(), evidence_ref=uuid4(), reviewer_ref=uuid4(),
        disposition=ReviewDisposition.INSUFFICIENT_EVIDENCE,
    )
    return engine, proposal


def test_append_and_duplicate_rejection():
    engine, proposal = fixture()
    cid, did = uuid4(), uuid4()
    with engine.begin() as conn:
        assert append_offline_decision(conn, decision_id=did, company_id=cid,
                                       proposal=proposal) == did
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            append_offline_decision(conn, decision_id=uuid4(), company_id=cid,
                                    proposal=proposal)
    with engine.connect() as conn:
        row = conn.execute(select(ledger)).one()
        assert row.decision_id == did
        assert row.company_id == cid
        assert row.reviewer_ref == proposal.reviewer_ref
        assert row.created_at is not None


def test_rollback_preserves_empty_ledger():
    engine, proposal = fixture()
    with engine.connect() as conn:
        tx = conn.begin()
        append_offline_decision(conn, decision_id=uuid4(), company_id=uuid4(),
                                proposal=proposal)
        tx.rollback()
        assert conn.scalar(select(func.count()).select_from(ledger)) == 0


def test_activation_claim_rejected():
    engine, proposal = fixture()
    with engine.begin() as conn:
        with pytest.raises(ValueError):
            append_offline_decision(conn, decision_id=uuid4(), company_id=uuid4(),
                                    proposal=replace(proposal, authorizes_release=True))
        assert conn.scalar(select(func.count()).select_from(ledger)) == 0
