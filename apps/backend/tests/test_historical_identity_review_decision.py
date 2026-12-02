from uuid import UUID, uuid4

import pytest

from services.historical_identity_review_decision import (
    ReviewDisposition,
    validate_review_decision,
)


def proposal(**updates):
    fields = dict(case_ref=uuid4(), evidence_ref=uuid4(),
                  reviewer_ref=uuid4(),
                  disposition=ReviewDisposition.INSUFFICIENT_EVIDENCE)
    fields.update(updates)
    return validate_review_decision(**fields)


def test_every_disposition_remains_non_activating():
    for disposition in ReviewDisposition:
        decision = proposal(disposition=disposition)
        assert decision.disposition is disposition
        assert not decision.registration_enabled
        assert not decision.automatic_repair_allowed
        assert not decision.authorizes_release


def test_rejects_missing_or_untyped_references():
    for key in ("case_ref", "evidence_ref", "reviewer_ref"):
        for value in (None, True, str(uuid4()), UUID(int=0)):
            with pytest.raises(ValueError):
                proposal(**{key: value})


def test_rejects_reused_references_and_untyped_disposition():
    ref = uuid4()
    with pytest.raises(ValueError):
        proposal(case_ref=ref, evidence_ref=ref)
    with pytest.raises(ValueError):
        proposal(disposition="legitimate_historical_match")
