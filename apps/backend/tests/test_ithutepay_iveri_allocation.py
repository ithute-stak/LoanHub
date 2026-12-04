from dataclasses import replace
from decimal import Decimal
import pytest
from integrations.ithutepay_batlokoa_handshake import COMPANY_ID, BatlokoaHandshakeError
from integrations.ithutepay_iveri_drafts import DraftEvidence
from integrations.ithutepay_iveri_allocation import preview_allocation, compare_previews, require_repayment_authority

EVIDENCE = DraftEvidence("11111111-1111-4111-8111-111111111111","opaque-reference-1",
    Decimal("2000"),"review",1)
ARGS = dict(verified_company_id=COMPANY_ID,loan_company_id=COMPANY_ID,
    loan_id="22222222-2222-4222-8222-222222222222",expected_reference=EVIDENCE.reference,
    expected_amount=Decimal("2000"),outstanding=Decimal("5000"),evidence=EVIDENCE)


def test_preview_never_posts():
    first = preview_allocation(**ARGS)
    assert first.projected_outstanding == Decimal("3000")
    assert first.repayment_posting_enabled is False
    assert compare_previews(first,preview_allocation(**ARGS)) == "duplicate_preview"
    assert compare_previews(first,preview_allocation(**{**ARGS,"loan_id":"33333333-3333-4333-8333-333333333333"})) == "conflict"
    with pytest.raises(BatlokoaHandshakeError):
        require_repayment_authority()


@pytest.mark.parametrize("changes", [
    {"loan_company_id":"another-company"},
    {"outstanding":Decimal("1999")},
    {"expected_amount":Decimal("2001")},
    {"evidence":replace(EVIDENCE,state="cancelled")},
    {"evidence":replace(EVIDENCE,repayment_posting_enabled=True)},
    {"expected_reference":"different-reference"},
])
def test_invalid_allocations(changes):
    with pytest.raises(BatlokoaHandshakeError):
        preview_allocation(**{**ARGS,**changes})
