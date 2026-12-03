from services.historical_identity_review_worklist import (
    build_historical_review_worklist,
)


def evidence():
    return {
        "report_version": 5,
        "safe_to_execute": False,
        "production_approved": False,
        "registration_enabled": False,
        "legacy_cross_source_audit_complete": True,
        "legacy_cross_source_counts": {
            "national_id_overlap_groups": 113,
            "passport_overlap_groups": 6,
            "repeated_legacy_passport_groups": 0,
        },
        "legacy_linkage_review_complete": True,
        "legacy_linkage_review": {
            "matching_identity_groups": 113,
            "linked_only_groups": 96,
            "mixed_linkage_groups": 15,
            "unlinked_only_groups": 2,
            "unresolved_identity_groups": 17,
        },
    }


def test_worklist_separates_review_categories_without_granting_authority():
    result = build_historical_review_worklist(evidence())
    assert result.evidence_complete
    assert [(t.category, t.group_count) for t in result.tasks] == [
        ("mixed_national_id_linkage", 15),
        ("unlinked_national_id", 2),
        ("passport_overlap", 6),
    ]
    assert result.registration_enabled is False
    assert result.automatic_repair_allowed is False


def test_inconsistent_or_enabling_evidence_is_rejected():
    for key in ("safe_to_execute", "production_approved", "registration_enabled"):
        report = evidence()
        report[key] = True
        assert not build_historical_review_worklist(report).evidence_complete
    report = evidence()
    report["legacy_linkage_review"]["unresolved_identity_groups"] = 0
    assert not build_historical_review_worklist(report).evidence_complete
    assert not build_historical_review_worklist({}).evidence_complete


def test_untrusted_extra_fields_never_returned():
    report = evidence()
    report["legacy_linkage_review"]["private_value"] = "synthetic-secret"
    assert "synthetic-secret" not in repr(build_historical_review_worklist(report))


def test_repeated_passports_require_a_separate_review_task():
    report = evidence()
    report["legacy_cross_source_counts"]["repeated_legacy_passport_groups"] = 3
    outcome = build_historical_review_worklist(report)
    assert outcome.evidence_complete is True
    assert outcome.tasks[-1].category == "repeated_legacy_passport"
    assert outcome.tasks[-1].group_count == 3
    assert outcome.automatic_repair_allowed is False


def test_zero_review_groups_do_not_authorize_activation():
    report = evidence()
    report["legacy_cross_source_counts"]["passport_overlap_groups"] = 0
    report["legacy_linkage_review"].update({
        "linked_only_groups": 113,
        "mixed_linkage_groups": 0,
        "unlinked_only_groups": 0,
        "unresolved_identity_groups": 0,
    })
    outcome = build_historical_review_worklist(report)
    assert outcome.evidence_complete is True
    assert outcome.tasks == ()
    assert outcome.registration_enabled is False
    assert outcome.automatic_repair_allowed is False
