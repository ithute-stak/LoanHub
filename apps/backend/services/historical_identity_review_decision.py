"""Offline decision validation only; not identity repair or authorization.

Opaque identifiers are issued by a future authorized case reader. This module
does not authenticate reviewers, persist evidence, or trust caller claims as
production approval.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from uuid import UUID


class ReviewDisposition(str, Enum):
    LEGITIMATE_HISTORICAL_MATCH = "legitimate_historical_match"
    REQUIRES_LINKAGE_REVIEW = "requires_linkage_review"
    REQUIRES_IDENTITY_REVIEW = "requires_identity_review"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


@dataclass(frozen=True)
class HistoricalReviewDecision:
    case_ref: UUID
    evidence_ref: UUID
    reviewer_ref: UUID
    disposition: ReviewDisposition
    registration_enabled: bool = False
    automatic_repair_allowed: bool = False
    authorizes_release: bool = False


def validate_review_decision(
    *, case_ref: UUID, evidence_ref: UUID, reviewer_ref: UUID,
    disposition: ReviewDisposition,
) -> HistoricalReviewDecision:
    """Validate a proposed decision, without attesting evidence or reviewer."""
    if any(type(value) is not UUID or value.int == 0 for value in (
        case_ref, evidence_ref, reviewer_ref,
    )):
        raise ValueError("Nonzero opaque UUID references required")
    if len({case_ref, evidence_ref, reviewer_ref}) != 3:
        raise ValueError("Separate case, evidence and reviewer references required")
    if type(disposition) is not ReviewDisposition:
        raise ValueError("Explicit review disposition required")
    return HistoricalReviewDecision(
        case_ref, evidence_ref, reviewer_ref, disposition,
    )
