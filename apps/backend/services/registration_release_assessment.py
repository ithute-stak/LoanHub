"""Phase 89: non-activating checklist for Batlokoa new-client rollout.

Consumes only approved aggregate reports and operator attestations. It is
deliberately NOT a feature flag and has no code path to enable registration.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


REQUIRED_APPROVALS = (
    "database_owner",
    "identity_data_steward",
    "security_reviewer",
    "loanhub_operations",
    "batlokoa_business_owner",
)
REQUIRED_CERTIFICATIONS = (
    "normalized_index_ddl_verified",
    "all_identity_writers_reviewed",
    "full_registration_postgres_passed",
    "bank_encryption_and_key_management_reviewed",
    "external_debt_semantics_reviewed",
    "staff_branch_authorization_reviewed",
    "production_rollback_rehearsed",
)


@dataclass(frozen=True)
class RegistrationReleaseAssessment:
    reviewable: bool
    missing_approvals: tuple[str, ...]
    missing_certifications: tuple[str, ...]
    pending_data_review: bool
    registration_enabled: bool = False
    authorization_to_deploy: bool = False
    automatic_migration_allowed: bool = False
    confirmed_linked_national_id_groups: int | None = None
    unresolved_national_id_groups: int | None = None
    passport_review_groups: int | None = None


def assess_registration_release(
    *,
    audit_report: Mapping[str, object] | None,
    approvals: Mapping[str, bool],
    certifications: Mapping[str, bool],
) -> RegistrationReleaseAssessment:
    """Assess documentation completeness without granting operational access.

    No role-supplied boolean can authorize deployment; independent approval,
    index installation and actual runtime feature activation occur elsewhere.
    The actual database is never queried or modified by this function.
    """
    if not isinstance(approvals, Mapping) or not isinstance(certifications, Mapping):
        raise ValueError("Explicit independent approval and certification maps required")
    missing_approvals = tuple(
        key for key in REQUIRED_APPROVALS if approvals.get(key) is not True
    )
    missing_certifications = tuple(
        key for key in REQUIRED_CERTIFICATIONS
        if certifications.get(key) is not True
    )
    report = audit_report if isinstance(audit_report, Mapping) else {}
    counts = report.get("legacy_cross_source_counts")
    complete = (
        report.get("legacy_cross_source_audit_complete") is True
        and isinstance(counts, Mapping)
        and all(type(counts.get(key)) is int and counts[key] >= 0
                for key in (
                    "national_id_overlap_groups",
                    "passport_overlap_groups",
                    "repeated_legacy_passport_groups",
                ))
    )
    historical_collision = (
        not complete or any(counts[key] > 0 for key in (
            "national_id_overlap_groups",
            "passport_overlap_groups",
            "repeated_legacy_passport_groups",
        ))
    )
    # A top-level "candidate" flag is not independent proof that the
    # historical linkage worklist has been examined. Require the current
    # aggregate triage evidence and reconcile it with the overlap count.
    triage = report.get("legacy_linkage_review")
    triage_complete = (
        report.get("legacy_linkage_review_complete") is True
        and isinstance(triage, Mapping)
        and all(
            type(triage.get(key)) is int and triage[key] >= 0
            for key in ("matching_identity_groups", "unresolved_identity_groups")
        )
        and complete
        and triage["matching_identity_groups"]
            == counts["national_id_overlap_groups"]
        and triage["unresolved_identity_groups"] == 0
    )
    report_ready = (
        triage_complete
        and complete
        and report.get("operator_review_candidate") is True
        and report.get("safe_to_execute") is False
        and report.get("production_approved") is False
        and report.get("registration_enabled") is False
    )
    # Informational reviewer breakdown only. A consistent linked-only group
    # is not a new duplicate, but aggregate evidence never grants release.
    linked_only = unresolved = passport_review = None
    if complete:
        passport_review = counts["passport_overlap_groups"]
        if (
            report.get("legacy_linkage_review_complete") is True
            and isinstance(triage, Mapping)
            and all(type(triage.get(k)) is int and triage[k] >= 0 for k in (
                "matching_identity_groups", "linked_only_groups",
                "mixed_linkage_groups", "unlinked_only_groups",
                "unresolved_identity_groups",
            ))
            and triage["matching_identity_groups"] == counts["national_id_overlap_groups"]
            and triage["linked_only_groups"] + triage["mixed_linkage_groups"]
                + triage["unlinked_only_groups"] == triage["matching_identity_groups"]
            and triage["mixed_linkage_groups"] + triage["unlinked_only_groups"]
                == triage["unresolved_identity_groups"]
        ):
            linked_only = triage["linked_only_groups"]
            unresolved = triage["unresolved_identity_groups"]
    return RegistrationReleaseAssessment(
        reviewable=bool(
            report_ready and not historical_collision
            and not missing_approvals and not missing_certifications
        ),
        missing_approvals=missing_approvals,
        missing_certifications=missing_certifications,
        pending_data_review=not report_ready or historical_collision,
        confirmed_linked_national_id_groups=linked_only,
        unresolved_national_id_groups=unresolved,
        passport_review_groups=passport_review,
    )


# The restricted release has its own review path. The strict assessment above
# remains unchanged; historical reconciliation is never marked complete here.
RESTRICTED_REQUIRED_CERTIFICATIONS = REQUIRED_CERTIFICATIONS + (
    "global_historical_matches_rejected_transactionally",
    "legacy_writer_contention_reviewed",
    "off_host_key_recovery_verified",
    "restricted_gateway_ui_and_field_fidelity_reviewed",
)


@dataclass(frozen=True)
class RestrictedNewClientReleaseAssessment:
    reviewable: bool
    missing_approvals: tuple[str, ...]
    missing_certifications: tuple[str, ...]
    scope_change_approved: bool
    aggregate_audit_valid: bool
    historical_reconciliation_pending: bool
    registration_enabled: bool = False
    authorization_to_deploy: bool = False
    automatic_migration_allowed: bool = False


def assess_restricted_new_client_release(
    *,
    audit_report: Mapping[str, object] | None,
    approvals: Mapping[str, bool],
    certifications: Mapping[str, bool],
    scope_change_approved: bool = False,
) -> RestrictedNewClientReleaseAssessment:
    """Review-only criteria for a separately approved genuinely-new-only scope.

    Historical overlaps can remain open only if every matching applicant is
    rejected transactionally. Never use this result as a runtime gate, data
    repair authorization, or substitute for independent reviewer attestations.
    """
    strict = assess_registration_release(
        audit_report=audit_report, approvals=approvals, certifications=certifications,
    )
    report = audit_report if isinstance(audit_report, Mapping) else {}
    missing_certifications = tuple(
        key for key in RESTRICTED_REQUIRED_CERTIFICATIONS
        if certifications.get(key) is not True
    )
    normalized_fields = ("national_id", "passport", "phone", "email")
    legacy_fields = ("national_id_overlap_groups", "passport_overlap_groups",
                     "repeated_legacy_passport_groups")
    counts = report.get("legacy_cross_source_counts")
    triage = report.get("legacy_linkage_review")
    def valid_counts(value: object, fields: tuple[str, ...]) -> bool:
        return isinstance(value, Mapping) and all(
            type(value.get(key)) is int and value[key] >= 0 for key in fields
        )

    def zero_normalized(field: str) -> bool:
        value = report.get(field)
        return valid_counts(value, normalized_fields) and all(
            value[key] == 0 for key in normalized_fields
        )

    legacy_valid = (
        report.get("legacy_cross_source_audit_complete") is True
        and valid_counts(counts, legacy_fields)
        and report.get("legacy_linkage_review_complete") is True
        and valid_counts(triage, ("matching_identity_groups", "linked_only_groups",
                                 "mixed_linkage_groups", "unlinked_only_groups",
                                 "unresolved_identity_groups"))
        and triage["matching_identity_groups"] == counts["national_id_overlap_groups"]
        and triage["linked_only_groups"] + triage["mixed_linkage_groups"]
            + triage["unlinked_only_groups"] == triage["matching_identity_groups"]
        and triage["unresolved_identity_groups"] <= triage["matching_identity_groups"]
    )
    audit_valid = bool(
        type(report.get("report_version")) is int and report["report_version"] == 5
        and zero_normalized("collision_groups")
        and zero_normalized("blank_identity_rows")
        and report.get("candidate_index_names") == []
        and legacy_valid
        and report.get("safe_to_execute") is False
        and report.get("production_approved") is False
        and report.get("registration_enabled") is False
    )
    # Even a valid zero-overlap snapshot cannot authorize data repair. A
    # positive or incomplete historical audit stays visibly pending.
    historical_pending = bool(
        not legacy_valid or any(counts[key] > 0 for key in legacy_fields)
        or triage["unresolved_identity_groups"] > 0
        or report.get("requires_manual_legacy_reconciliation") is not False
    )
    return RestrictedNewClientReleaseAssessment(
        reviewable=bool(scope_change_approved is True and audit_valid
                        and not strict.missing_approvals and not missing_certifications),
        missing_approvals=strict.missing_approvals,
        missing_certifications=missing_certifications,
        scope_change_approved=scope_change_approved is True,
        aggregate_audit_valid=audit_valid,
        historical_reconciliation_pending=historical_pending,
    )
