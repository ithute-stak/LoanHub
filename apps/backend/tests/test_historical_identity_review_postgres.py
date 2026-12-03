"""Opt-in actual PostgreSQL tests, isolated synthetic schema only."""
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from services.historical_identity_review_decision import (
    ReviewDisposition, validate_review_decision,
)
from services.historical_identity_review_postgres import (
    ACK, install_sandbox_ledger, append_sandbox_proposal,
)


@pytest.fixture
def sandbox():
    url = os.getenv("LOANHUB_REGISTRATION_ROLLOUT_SANDBOX_URL")
    if not url or os.getenv("LOANHUB_REGISTRATION_ROLLOUT_SANDBOX_ACK") != ACK:
        pytest.skip("Disposable database not configured")
    engine = create_engine(url)
    schema = "review_ledger_" + uuid4().hex
    installed = False
    try:
        with engine.begin() as conn:
            if conn.dialect.name != "postgresql":
                pytest.skip("PostgreSQL required")
            if not conn.execute(text("SELECT current_database()")).scalar_one().endswith("_sandbox"):
                pytest.skip("Sandbox database required")
            install_sandbox_ledger(conn, schema=schema, acknowledgment=ACK)
        installed = True
        yield engine, schema
    finally:
        if installed:
            with engine.begin() as conn:
                conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        engine.dispose()


def test_append_duplicate_rollback_and_mutation_guard(sandbox):
    engine, schema = sandbox
    table = f"{schema}.historical_identity_review_decisions"
    proposal = validate_review_decision(
        case_ref=uuid4(), evidence_ref=uuid4(), reviewer_ref=uuid4(),
        disposition=ReviewDisposition.INSUFFICIENT_EVIDENCE,
    )
    cid, did = uuid4(), uuid4()

    def append(conn, decision_id):
        return append_sandbox_proposal(conn, schema=schema, acknowledgment=ACK,
            decision_id=decision_id, company_id=cid, proposal=proposal)

    with engine.connect() as conn:
        tx = conn.begin()
        append(conn, did)
        tx.rollback()
        assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0
    with engine.begin() as conn:
        assert append(conn, did) == did
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            append(conn, uuid4())
    for sql in (f"UPDATE {table} SET disposition='requires_identity_review'",
                f"DELETE FROM {table}", f"TRUNCATE TABLE {table}"):
        with pytest.raises(DBAPIError, match="Review history is append-only"):
            with engine.begin() as conn:
                conn.execute(text(sql))
    with engine.connect() as conn:
        assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 1
