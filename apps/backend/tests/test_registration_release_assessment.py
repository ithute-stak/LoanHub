"""Phase 89: report and approvals cannot self-enable production registration."""
from services.registration_release_assessment import (
    REQUIRED_APPROVALS,
    REQUIRED_CERTIFICATIONS,
    assess_registration_release,
)


def report(**updates):
    data = {
        "legacy_cross_source_audit_complete": True,
        "legacy_cross_source_counts": {
            "national_id_overlap_groups": 0,
            "passport_overlap_groups": 0,
            "repeated_legacy_passport_groups": 0,
        },
        "legacy_linkage_review_complete": True,
        "legacy_linkage_review": {
            "matching_identity_groups": 0,
            "unresolved_identity_groups": 0,
        },
        "operator_review_candidate": True,
        "safe_to_execute": False,
        "production_approved": False,
        "registration_enabled": False,
    }
    data.update(updates)
    return data


def all_true(keys):
    return {key: True for key in keys}


def assess(audit=None, *, approvals=None, certifications=None):
    return assess_registration_release(
        audit_report=report() if audit is None else audit,
        approvals=all_true(REQUIRED_APPROVALS) if approvals is None else approvals,
        certifications=(
            all_true(REQUIRED_CERTIFICATIONS)
            if certifications is None else certifications
        ),
    )


def test_complete_checklist_still_cannot_activate_registration_or_migration():
    outcome = assess()
    assert outcome.reviewable is True
    assert outcome.registration_enabled is False
    assert outcome.authorization_to_deploy is False
    assert outcome.automatic_migration_allowed is False


def test_missing_any_independent_approval_blocks_review():
    for key in REQUIRED_APPROVALS:
        approvals = all_true(REQUIRED_APPROVALS)
        approvals[key] = False
        outcome = assess(approvals=approvals)
        assert outcome.reviewable is False
        assert key in outcome.missing_approvals


def test_missing_any_certification_blocks_review():
    for key in REQUIRED_CERTIFICATIONS:
        certs = all_true(REQUIRED_CERTIFICATIONS)
        certs[key] = False
        outcome = assess(certifications=certs)
        assert outcome.reviewable is False
        assert key in outcome.missing_certifications


def test_historical_passport_collision_blocks_review():
    audit = report(legacy_cross_source_counts={
        "national_id_overlap_groups": 0,
        "passport_overlap_groups": 1,
        "repeated_legacy_passport_groups": 0,
    })
    result = assess(audit)
    assert result.reviewable is False
    assert result.pending_data_review is True


def test_missing_audit_and_forged_enabling_fields_fail_closed():
    assert assess({}).reviewable is False
    assert assess(report(registration_enabled=True)).reviewable is False
    assert assess(report(production_approved=True)).reviewable is False
    assert assess(report(safe_to_execute=True)).reviewable is False
    assert assess(report(legacy_cross_source_audit_complete=False)).reviewable is False


def test_boolean_and_malformed_historical_counts_not_trusted():
    for count in (True, None, -1, "0"):
        audit = report(legacy_cross_source_counts={
            "national_id_overlap_groups": count,
            "passport_overlap_groups": 0,
            "repeated_legacy_passport_groups": 0,
        })
        result = assess(audit)
        assert result.reviewable is False
        assert result.pending_data_review is True


def test_unverified_linkage_triage_cannot_be_bypassed_by_approvals():
    for audit in (
        report(legacy_linkage_review_complete=False),
        report(legacy_linkage_review=None),
        report(legacy_linkage_review={
            "matching_identity_groups": 0,
            "unresolved_identity_groups": 1,
        }),
        report(legacy_linkage_review={
            "matching_identity_groups": True,
            "unresolved_identity_groups": 0,
        }),
        report(legacy_linkage_review={
            "matching_identity_groups": 1,
            "unresolved_identity_groups": 0,
        }),
    ):
        outcome = assess(audit)
        assert outcome.reviewable is False
        assert outcome.pending_data_review is True
        assert outcome.registration_enabled is False
        assert outcome.authorization_to_deploy is False


def test_production_like_overlap_breakdown_never_grants_release():
    audit = report(
        legacy_cross_source_counts={
            "national_id_overlap_groups": 113,
            "passport_overlap_groups": 6,
            "repeated_legacy_passport_groups": 0,
        },
        legacy_linkage_review={
            "matching_identity_groups": 113,
            "linked_only_groups": 96,
            "mixed_linkage_groups": 15,
            "unlinked_only_groups": 2,
            "unresolved_identity_groups": 17,
        },
        operator_review_candidate=False,
    )
    outcome = assess(audit)
    assert outcome.confirmed_linked_national_id_groups == 96
    assert outcome.unresolved_national_id_groups == 17
    assert outcome.passport_review_groups == 6
    assert outcome.pending_data_review is True
    assert outcome.reviewable is False
    assert outcome.registration_enabled is False
    assert outcome.authorization_to_deploy is False
    assert outcome.automatic_migration_allowed is False


def test_inconsistent_breakdown_never_claims_confirmed_links():
    audit = report(legacy_linkage_review={
        "matching_identity_groups": 0,
        "linked_only_groups": 1,
        "mixed_linkage_groups": 0,
        "unlinked_only_groups": 0,
        "unresolved_identity_groups": 0,
    })
    outcome = assess(audit)
    assert outcome.confirmed_linked_national_id_groups is None
    assert outcome.unresolved_national_id_groups is None
    assert outcome.registration_enabled is False


from services.registration_release_assessment import (
    RESTRICTED_REQUIRED_CERTIFICATIONS,
    assess_restricted_new_client_release,
)


def restricted_report(**updates):
    data = report(
        report_version=5,
        collision_groups=dict.fromkeys(("national_id", "passport", "phone", "email"), 0),
        blank_identity_rows=dict.fromkeys(("national_id", "passport", "phone", "email"), 0),
        candidate_index_names=[],
        legacy_cross_source_counts={
            "national_id_overlap_groups": 7,
            "passport_overlap_groups": 2,
            "repeated_legacy_passport_groups": 1,
        },
        legacy_linkage_review={
            "matching_identity_groups": 7,
            "linked_only_groups": 4,
            "mixed_linkage_groups": 2,
            "unlinked_only_groups": 1,
            "unresolved_identity_groups": 3,
        },
        operator_review_candidate=False,
        requires_manual_legacy_reconciliation=True,
    )
    data.update(updates)
    return data


def restricted(audit=None, *, approvals=None, certs=None, scope=True):
    return assess_restricted_new_client_release(
        audit_report=restricted_report() if audit is None else audit,
        approvals=all_true(REQUIRED_APPROVALS) if approvals is None else approvals,
        certifications=(all_true(RESTRICTED_REQUIRED_CERTIFICATIONS)
                        if certs is None else certs),
        scope_change_approved=scope,
    )


def test_restricted_scope_only_allows_review_not_actual_release():
    outcome = restricted()
    assert outcome.reviewable is True
    assert outcome.aggregate_audit_valid is True
    assert outcome.historical_reconciliation_pending is True
    assert outcome.registration_enabled is False
    assert outcome.authorization_to_deploy is False
    assert outcome.automatic_migration_allowed is False
    assert assess(restricted_report()).reviewable is False


def test_restricted_scope_requires_explicit_scope_approval():
    for invalid in (False, None, 1, "yes"):
        outcome = restricted(scope=invalid)
        assert outcome.reviewable is False
        assert outcome.scope_change_approved is False


def test_restricted_scope_does_not_remove_any_approval_or_certification():
    for key in REQUIRED_APPROVALS:
        approvals = all_true(REQUIRED_APPROVALS)
        approvals.pop(key)
        outcome = restricted(approvals=approvals)
        assert outcome.reviewable is False and key in outcome.missing_approvals
    for key in RESTRICTED_REQUIRED_CERTIFICATIONS:
        certs = all_true(RESTRICTED_REQUIRED_CERTIFICATIONS)
        certs.pop(key)
        outcome = restricted(certs=certs)
        assert outcome.reviewable is False and key in outcome.missing_certifications


def test_restricted_scope_still_rejects_incomplete_or_unsafe_audits():
    for audit in (
        {},
        restricted_report(report_version=True),
        restricted_report(collision_groups={"national_id": 0}),
        restricted_report(collision_groups={"national_id": 1, "passport": 0,
                                            "phone": 0, "email": 0}),
        restricted_report(blank_identity_rows={"national_id": 0, "passport": 0,
                                                "phone": 0, "email": True}),
        restricted_report(candidate_index_names=["missing"]),
        restricted_report(legacy_cross_source_audit_complete=False),
        restricted_report(legacy_linkage_review_complete=False),
        restricted_report(legacy_cross_source_counts=None),
        restricted_report(legacy_linkage_review=None),
        restricted_report(legacy_linkage_review={
            **restricted_report()["legacy_linkage_review"], "linked_only_groups": 99,
        }),
        restricted_report(safe_to_execute=True),
        restricted_report(production_approved=True),
        restricted_report(registration_enabled=True),
    ):
        outcome = restricted(audit)
        assert outcome.reviewable is False
        assert outcome.aggregate_audit_valid is False
        assert outcome.registration_enabled is False
        assert outcome.authorization_to_deploy is False
