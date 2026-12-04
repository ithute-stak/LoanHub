"""Offline client contract for test card drafts; never allocates loan repayments."""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json
import re
from uuid import UUID
import httpx
from .ithutepay_batlokoa_handshake import COMPANY_ID, BatlokoaHandshakeError

PATH = "/api/v1/iveri/drafts"
ORIGIN = "https://api.pay.ithute.co.ls"


@dataclass(frozen=True)
class DraftEvidence:
    draft_id: str
    reference: str
    amount: Decimal
    state: str
    version: int
    repayment_posting_enabled: bool = False


def prepare_draft(*, verified_company_id: str, reference: str, key: str,
                  amount: Decimal) -> bytes:
    if verified_company_id != COMPANY_ID:
        raise BatlokoaHandshakeError("Unverified company")
    if any(not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{16,64}", v)
           for v in (reference, key)):
        raise BatlokoaHandshakeError("Opaque draft identifiers required")
    if not isinstance(amount, Decimal) or not amount.is_finite() or not 0 < amount <= Decimal("99999999.99"):
        raise BatlokoaHandshakeError("Invalid draft amount")
    if amount != amount.quantize(Decimal("0.01")):
        raise BatlokoaHandshakeError("Exact cents required")
    return json.dumps({"reference": reference, "amount": format(amount, ".2f")},
                      separators=(",", ":")).encode()


def rehearse_draft(*, verified_company_id: str, reference: str, key: str,
                   amount: Decimal, test_api_key: str, timestamp: int, nonce: str,
                   transport: httpx.MockTransport) -> DraftEvidence:
    if not isinstance(transport, httpx.MockTransport):
        raise BatlokoaHandshakeError("Offline transport only")
    body = prepare_draft(verified_company_id=verified_company_id, reference=reference,
                         key=key, amount=amount)
    if not re.fullmatch(r"ipb_test_[A-Za-z0-9_-]{24,128}", test_api_key):
        raise BatlokoaHandshakeError("Dedicated test API key required")
    if type(timestamp) is not int or timestamp <= 0 or not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", nonce):
        raise BatlokoaHandshakeError("Invalid signature inputs")
    canonical = f"{timestamp}\n{nonce}\nPOST\n{PATH}\n{hashlib.sha256(body).hexdigest()}".encode()
    signature = hmac.new(test_api_key.encode(), canonical, hashlib.sha256).hexdigest()
    headers = {"Authorization": "Bearer " + test_api_key, "Idempotency-Key": key,
               "X-IPB-Timestamp": str(timestamp), "X-IPB-Nonce": nonce,
               "X-IPB-Signature": signature, "Content-Type": "application/json"}
    try:
        with httpx.Client(transport=transport, trust_env=False, follow_redirects=False, timeout=5) as client:
            response = client.post(ORIGIN + PATH, content=body, headers=headers)
        if response.status_code != 200:
            raise ValueError("Unexpected response")
        value = response.json()
        if (value["reference"] != reference or value["amount"] != format(amount, ".2f")
                or value["currency"] != "LSL" or value["dispatch_enabled"] is not False
                or value["state"] not in ("draft", "review", "cancelled")
                or type(value["version"]) is not int or value["version"] < 0
                or not UUID(value["id"]).int):
            raise ValueError("Invalid response")
        return DraftEvidence(str(UUID(value["id"])), reference, amount, value["state"], value["version"])
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError, InvalidOperation):
        raise BatlokoaHandshakeError("Unverified card draft response") from None
