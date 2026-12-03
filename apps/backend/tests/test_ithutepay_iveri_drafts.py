from decimal import Decimal
import hashlib
import hmac
import httpx
import pytest
from integrations.ithutepay_iveri_drafts import rehearse_draft, PATH
from integrations.ithutepay_batlokoa_handshake import COMPANY_ID, BatlokoaHandshakeError

KEY = "ipb_test_" + "x" * 32
ARGS = dict(verified_company_id=COMPANY_ID, reference="loan-fixture-0001",
            key="draft-fixture-0001", amount=Decimal("2000"), test_api_key=KEY,
            timestamp=1796313600, nonce="n"*32)
RESPONSE = {"id":"11111111-1111-4111-8111-111111111111", "reference":ARGS["reference"],
            "amount":"2000.00", "currency":"LSL", "state":"draft", "version":0,
            "dispatch_enabled":False}


def test_signed_draft_contract():
    def handler(request):
        assert request.url.path == PATH
        assert request.headers["Idempotency-Key"] == ARGS["key"]
        canonical = f"{ARGS['timestamp']}\n{ARGS['nonce']}\nPOST\n{PATH}\n{hashlib.sha256(request.content).hexdigest()}".encode()
        assert request.headers["X-IPB-Signature"] == hmac.new(KEY.encode(), canonical, hashlib.sha256).hexdigest()
        return httpx.Response(200, json=RESPONSE)
    result = rehearse_draft(**ARGS, transport=httpx.MockTransport(handler))
    assert result.amount == Decimal("2000")
    assert not result.repayment_posting_enabled


@pytest.mark.parametrize("change", [{"amount":"1.00"}, {"state":"succeeded"},
    {"dispatch_enabled":True}, {"reference":"other"}, {"currency":"ZAR"}])
def test_reject_mismatched_evidence(change):
    with pytest.raises(BatlokoaHandshakeError):
        rehearse_draft(**ARGS, transport=httpx.MockTransport(lambda r: httpx.Response(200, json={**RESPONSE, **change})))


def test_no_real_network_and_wrong_company():
    with pytest.raises(BatlokoaHandshakeError):
        rehearse_draft(**ARGS, transport=httpx.HTTPTransport())
    with pytest.raises(BatlokoaHandshakeError):
        rehearse_draft(**{**ARGS,"verified_company_id":"other"}, transport=httpx.MockTransport(lambda r: pytest.fail("Unexpected dispatch")))
