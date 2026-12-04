from dataclasses import replace
from datetime import date, datetime
from zoneinfo import ZoneInfo
import hashlib
import hmac
import json
import httpx
import pytest

from integrations.ithutepay_repayment_preview import (
    SyntheticRepayment, PreviewConfiguration, PreviewError, PATH, FLAGS,
    expected_response, verify_response, perform_fixture_preview, signed_headers,
)

CONFIG=PreviewConfiguration("11111111-1111-4111-8111-111111111111",
    "22222222-2222-4222-8222-222222222222","ipb_test_"+"x"*40,enabled=True)
DAY=date(2026,12,4)
FIXTURE=SyntheticRepayment("fixture-loan","fixture-installment",1,75000,100000,
    100000,150000,100000,True,"none","active",DAY)


def test_signature_exact_body_and_path():
    body=b'{"example":true}'
    nonce="test-nonce-1234567890123456789"
    headers=signed_headers(CONFIG.api_key,body,timestamp=123,nonce=nonce)
    canonical=f"123\n{nonce}\nPOST\n{PATH}\n{hashlib.sha256(body).hexdigest()}".encode()
    assert headers["X-IPB-Signature"]==hmac.new(CONFIG.api_key.encode(),canonical,hashlib.sha256).hexdigest()
    assert CONFIG.api_key not in repr(CONFIG)


@pytest.mark.parametrize("changes,outcome,amount",[
    ({},"offline_plan_prepared",75000),
    ({"prior_attempt":"unknown"},"reconcile_original",0),
    ({"prior_attempt":"declined"},"retry_not_authorized",0),
    ({"mandate_state":"revoked"},"mandate_unavailable",0),
    ({"outstanding_minor":0},"nothing_due",0),
    ({"partial_amount_allowed":False},"amount_change_requires_permission",0),
    ({"mandate_remaining_minor":0},"mandate_limit_reached",0),
    ({"due_on":date(2027,1,1)},"outside_due_date",0),
])
def test_expected_contract(changes,outcome,amount):
    fixture=replace(FIXTURE,**changes)
    response=expected_response(fixture,CONFIG,DAY)
    assert response["outcome"]==outcome and response["planned_minor"]==amount
    assert all(response[k] is False for k in FLAGS)
    assert verify_response(response,fixture,CONFIG,DAY)==response


@pytest.mark.parametrize("change",[
    {"planned_minor":75001},{"planned_minor":True},{"posting_enabled":True},
    {"execution_authorized":True},{"snapshot_fingerprint":"a"*64},
    {"source":"provider"},{"extra":"sensitive"},{"as_of":"2027-01-01"},
])
def test_response_drift(change):
    with pytest.raises(PreviewError):
        verify_response({**expected_response(FIXTURE,CONFIG,DAY),**change},FIXTURE,CONFIG,DAY)


def test_scope_mismatch():
    response=expected_response(FIXTURE,CONFIG,DAY)
    with pytest.raises(PreviewError):
        verify_response(response,FIXTURE,replace(CONFIG,application_id="33333333-3333-4333-8333-333333333333"),DAY)


@pytest.mark.parametrize("changes",[
    {"loan_reference":"real-loan"},{"outstanding_minor":-1},{"requested_minor":True},
    {"partial_amount_allowed":1},{"mandate_state":"approved"},{"snapshot_version":-1},
])
def test_reject_non_fixture_or_invalid_fields(changes):
    with pytest.raises(PreviewError):
        replace(FIXTURE,**changes).payload()


@pytest.mark.parametrize("changes",[
    {"enabled":False},{"api_key":"ipb_live_"+"x"*40},{"origin":"http://api.pay.ithute.co.ls"},
    {"origin":"https://api.pay.ithute.co.ls@evil.example"},{"origin":"https://evil.example"},
    {"origin":"https://api.pay.ithute.co.ls/elsewhere"},{"application_id":"invalid"},
])
def test_disabled_or_invalid_configuration_never_accesses_network(monkeypatch,changes):
    def forbidden(**kwargs):
        raise AssertionError("Unexpected network client")
    monkeypatch.setattr(httpx,"Client",forbidden)
    with pytest.raises(PreviewError):
        perform_fixture_preview(FIXTURE,config=replace(CONFIG,**changes))


@pytest.mark.parametrize("mode",["ok","redirect","oversized","duplicate","unsafe"])
def test_mock_transport(mode,monkeypatch):
    today=datetime.now(ZoneInfo("Africa/Maseru")).date()
    fixture=replace(FIXTURE,due_on=today)
    expected=expected_response(fixture,CONFIG,today)
    calls=[]
    def handler(request):
        calls.append(request)
        assert request.method=="POST" and request.url.path==PATH
        assert json.loads(request.content)==fixture.payload()
        assert request.headers["authorization"]=="Bearer "+CONFIG.api_key
        if mode=="redirect":
            return httpx.Response(302,headers={"Location":"https://evil.example"})
        if mode=="oversized":
            return httpx.Response(200,stream=httpx.ByteStream(b"x"*16385))
        if mode=="duplicate":
            return httpx.Response(200,stream=httpx.ByteStream(b'{"source":"x","source":"y"}'))
        return httpx.Response(200,stream=httpx.ByteStream(json.dumps({**expected,**({"posting_enabled":True} if mode=="unsafe" else {})}).encode()))
    original=httpx.Client
    def factory(**kwargs):
        assert kwargs["follow_redirects"] is False and kwargs["trust_env"] is False
        return original(transport=httpx.MockTransport(handler),**kwargs)
    monkeypatch.setattr(httpx,"Client",factory)
    if mode=="ok":
        assert perform_fixture_preview(fixture,config=CONFIG)==expected
    else:
        with pytest.raises(PreviewError):
            perform_fixture_preview(fixture,config=CONFIG)
    assert len(calls)==1
