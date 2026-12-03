"""Counts-only operator worklist. No database access or release authority."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from services.registration_release_assessment import assess_registration_release


@dataclass(frozen=True)
class HistoricalReviewTask:
    category: str
    group_count: int
    review_action: str


@dataclass(frozen=True)
class HistoricalReviewWorklist:
    tasks: tuple[HistoricalReviewTask, ...]
    evidence_complete: bool
    registration_enabled: bool = False
    automatic_repair_allowed: bool = False


def build_historical_review_worklist(
    report: Mapping[str, object],
) -> HistoricalReviewWorklist:
    """Produce fixed, aggregate-only tasks; never expose individual identities.

    Counts are review units, not distinct clients. A passport overlap may
    overlap a national-ID group. No task is a repair or merge instruction.
    """
    if not isinstance(report, Mapping) or report.get("report_version") != 5:
        return HistoricalReviewWorklist((), False)
    if any(report.get(k) is not False for k in (
        "safe_to_execute", "production_approved", "registration_enabled",
    )):
        return HistoricalReviewWorklist((), False)
    assessment = assess_registration_release(
        audit_report=report, approvals={}, certifications={},
    )
    if (
        assessment.confirmed_linked_national_id_groups is None
        or assessment.unresolved_national_id_groups is None
        or assessment.passport_review_groups is None
    ):
        return HistoricalReviewWorklist((), False)
    triage = report["legacy_linkage_review"]
    counts = report["legacy_cross_source_counts"]
    tasks = (
        HistoricalReviewTask(
            "mixed_national_id_linkage", triage["mixed_linkage_groups"],
            "Verify existing borrower and company ownership against source records.",
        ),
        HistoricalReviewTask(
            "unlinked_national_id", triage["unlinked_only_groups"],
            "Verify identity and company account; record an authorized disposition.",
        ),
        HistoricalReviewTask(
            "passport_overlap", assessment.passport_review_groups,
            "Compare source identity evidence; preserve all financial history.",
        ),
        HistoricalReviewTask(
            "repeated_legacy_passport", counts["repeated_legacy_passport_groups"],
            "Review repeated historical passport evidence without automatic merging.",
        ),
    )
    return HistoricalReviewWorklist(
        tuple(task for task in tasks if task.group_count > 0), True,
    )
