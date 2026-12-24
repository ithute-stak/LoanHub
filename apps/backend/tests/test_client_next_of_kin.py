"""The staff wizard collects a complete, company-specific contact."""
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from database.schemas.company_clients import (
    CompanyClientProfileRead, CompanyClientRead, CompanyClientRegistration,
)
from services import company_client_service as service


BASE = dict(first_name="Example", last_name="Client", phone="50000000",
            gender="male", date_of_birth="1990-01-01", district="Maseru",
            employment_status="employed")
KIN = dict(name="  Example Contact ", relationship=" Sister ", phone="+266 5000-0001")


def test_contact_required_for_registration_but_optional_on_older_profiles():
    with pytest.raises(ValidationError) as error:
        CompanyClientRegistration(**BASE)
    assert error.value.errors()[0]["loc"] == ("next_of_kin",)
    assert CompanyClientProfileRead.model_fields["next_of_kin"].default is None
    assert "next_of_kin" not in CompanyClientRead.model_fields


@pytest.mark.parametrize("change", [
    {"name": " "}, {"relationship": ""}, {"phone": " "}, {"phone": "1234567"},
    {"phone": "1234567890123456"}, {"phone": "1234abcd"}, {"phone": "++26650000000"},
    {"address": "a" * 501}, {"borrower_id": "unexpected"},
])
def test_incomplete_or_invalid_contact(change):
    with pytest.raises(ValidationError) as error:
        CompanyClientRegistration(**BASE, next_of_kin={**KIN, **change})
    assert error.value.errors()[0]["loc"][0] == "next_of_kin"


@pytest.mark.parametrize("source", ["existing_borrower_link", "assisted_registration"])
def test_contact_is_stored_on_company_account(monkeypatch, source):
    payload = CompanyClientRegistration(**BASE, next_of_kin=KIN)
    contact = payload.next_of_kin.model_dump(exclude_none=True)
    assert contact == {"name": "Example Contact", "relationship": "Sister", "phone": "+26650000001"}
    db = MagicMock()
    ctx = SimpleNamespace(company_id=uuid4(), user=SimpleNamespace(id=uuid4()))
    borrower = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(service, "apply_company_account_opening_fee_snapshot", lambda *a, **kw: None)
    monkeypatch.setattr(service, "company_client_or_404", lambda *a, **kw: db.add.call_args.args[0])
    account = service._create_company_borrower_account(
        db, borrower=borrower, branch_id=uuid4(), context=ctx, source=source,
        fee_config=None, next_of_kin=contact,
    )
    assert account.company_id == ctx.company_id and account.borrower_id == borrower.id
    assert account.next_of_kin == contact
    assert not hasattr(borrower, "next_of_kin")
    db.commit.assert_called_once()
