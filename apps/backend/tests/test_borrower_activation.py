from uuid import uuid4

import pytest
from fastapi import HTTPException
from routers import borrower_activation as activation


def test_fail_closed(monkeypatch):
    for name in ("BORROWER_PORTAL_COMPANY_ID", "BORROWER_ACTIVATION_COMPANY_ID", "BORROWER_PORTAL_EXCHANGE_KEY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(HTTPException):
        activation.settings()
    monkeypatch.setenv("BORROWER_PORTAL_COMPANY_ID", str(uuid4()))
    monkeypatch.setenv("BORROWER_ACTIVATION_COMPANY_ID", str(uuid4()))
    monkeypatch.setenv("BORROWER_PORTAL_EXCHANGE_KEY", "a" * 64)
    with pytest.raises(HTTPException):
        activation.settings()


def test_verified_local_phone_only():
    assert activation.phone("+26650000000") == activation.phone("50000000")
    for value in (None, "5000000", "+2750000000", "50000000x"):
        with pytest.raises(HTTPException):
            activation.phone(value)


def test_ipay_scoped_proof(monkeypatch):
    import json
    import time
    import jwt
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from fastapi import Response
    from unittest.mock import MagicMock
    from types import SimpleNamespace as Obj

    key = Ed25519PrivateKey.generate()
    company, subject, challenge = uuid4(), uuid4(), uuid4()
    now = int(time.time())
    claims = dict(sub=str(subject), company=str(company), source="batlokoa",
                  jti=str(challenge), iat=now, exp=now+30, iss="ipay-customer-cards",
                  aud="loanhub:verified-link")

    def token(signer=key, **changes):
        return jwt.encode(dict(claims, **changes), signer, algorithm="EdDSA")

    monkeypatch.setenv("IPAY_LINK_PUBLIC_KEY_HEX", key.public_key().public_bytes_raw().hex())
    monkeypatch.setenv("IPAY_LINK_COMPANIES", json.dumps({str(company): "batlokoa"}))
    for name in ("BORROWER_ACTIVATION_COMPANY_ID", "BORROWER_PORTAL_COMPANY_ID"):
        monkeypatch.setenv(name, str(company))
    assert activation.ipay_proof(token()) == ("batlokoa",company,subject,challenge)
    for wrong in (token(signer=Ed25519PrivateKey.generate()), token(aud="wrong"),
                  token(exp=now-1), token(exp=now+500), token(source="loanhub"),
                  token(company=str(uuid4()))):
        with pytest.raises(HTTPException):
            activation.ipay_proof(wrong)
    db = MagicMock()
    row = db.execute.return_value.one_or_none
    row.return_value = None
    with pytest.raises(HTTPException):
        activation.ipay_link(Response(), token(), db)
    row.return_value = Obj(company_id=company, revoked_at=now)
    with pytest.raises(HTTPException):
        activation.ipay_link(Response(), token(), db)
    account = Obj(id=uuid4(), borrower_id=uuid4())
    user = Obj(id=uuid4(), is_verified=True, is_active=True, must_change_password=False)
    monkeypatch.setattr(activation, "bound_user", lambda *_: (account, user))
    db.query.return_value.filter.return_value.first.return_value = None
    result = activation.ipay_link(Response(), token(), db)
    assert result["account"] == str(account.id)
    assert set(result) == {"company","account","subject","challenge","source","borrower"}
    monkeypatch.setenv("IPAY_LINK_COMPANIES", json.dumps({str(company):"loanhub"}))
    monkeypatch.setattr(activation,"eligible",lambda *_:user)
    db.query.return_value.filter_by.return_value.one_or_none.return_value = user
    listed = db.query.return_value.join.return_value.filter.return_value.limit.return_value.all
    listed.return_value = [account]
    row.return_value = None
    assert activation.ipay_link(Response(),token(source="loanhub"),db)["source"] == "loanhub"
    listed.return_value = [account,account]
    with pytest.raises(HTTPException):
        activation.ipay_link(Response(),token(source="loanhub"),db)
    db.commit.assert_not_called()
