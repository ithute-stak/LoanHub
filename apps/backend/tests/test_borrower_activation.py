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
