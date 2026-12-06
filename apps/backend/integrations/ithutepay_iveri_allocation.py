"""Offline card repayment allocation preview; never writes loan balances."""
from dataclasses import dataclass
from decimal import Decimal
import hashlib
import json
from uuid import UUID
from .ithutepay_iveri_drafts import DraftEvidence, prepare_draft
from .ithutepay_batlokoa_handshake import COMPANY_ID, BatlokoaHandshakeError


def _identity(value):
    try:
        result = UUID(value)
        if result.int:
            return str(result)
    except (TypeError, ValueError, AttributeError):
        pass
    raise BatlokoaHandshakeError("Invalid allocation identity")


@dataclass(frozen=True)
class AllocationPreview:
    company_id: str
    loan_id: str
    draft_id: str
    amount: Decimal
    outstanding: Decimal
    projected_outstanding: Decimal
    allocation_key: str
    fingerprint: str
    repayment_posting_enabled: bool = False


def preview_allocation(*, verified_company_id: str, loan_company_id: str,
                       loan_id: str, expected_reference: str, expected_amount: Decimal,
                       outstanding: Decimal, evidence: DraftEvidence) -> AllocationPreview:
    if verified_company_id != COMPANY_ID or loan_company_id != verified_company_id:
        raise BatlokoaHandshakeError("Company scope mismatch")
    loan = _identity(loan_id)
    draft = _identity(evidence.draft_id)
    if (type(evidence) is not DraftEvidence or evidence.repayment_posting_enabled is not False
            or evidence.state not in ("draft","review") or type(evidence.version) is not int
            or evidence.version < 0 or evidence.reference != expected_reference
            or evidence.amount != expected_amount):
        raise BatlokoaHandshakeError("Draft evidence mismatch")
    prepare_draft(verified_company_id=verified_company_id,reference=expected_reference,
                  key="allocation-fixture",amount=expected_amount)
    if (not isinstance(outstanding,Decimal) or not outstanding.is_finite()
            or outstanding < expected_amount or outstanding > Decimal("99999999.99")
            or outstanding != outstanding.quantize(Decimal("0.01"))):
        raise BatlokoaHandshakeError("Invalid outstanding balance or overpayment")
    key = "iveri:repayment:"+draft
    payload = [verified_company_id,loan,draft,expected_reference,format(expected_amount,".2f")]
    fingerprint = hashlib.sha256(json.dumps(payload,separators=(",",":")).encode()).hexdigest()
    return AllocationPreview(verified_company_id,loan,draft,expected_amount,outstanding,
        outstanding-expected_amount,key,fingerprint)


def compare_previews(original: AllocationPreview, candidate: AllocationPreview) -> str:
    if original.allocation_key != candidate.allocation_key:
        return "distinct"
    if original.fingerprint != candidate.fingerprint:
        return "conflict"
    return "duplicate_preview"


def require_repayment_authority():
    raise BatlokoaHandshakeError("Certified card repayment posting unavailable")
