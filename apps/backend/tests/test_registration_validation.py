"""Synthetic wizard payloads only. No database or external services."""
from datetime import date, timedelta
from types import SimpleNamespace as NS
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from database.schemas.company_clients import CompanyClientRegistration
from services import company_client_service as service

KIN = dict(name="Lerato Example", relationship="Sister", phone="+266 5000-0001")
BASE = dict(first_name=" Palesa ", last_name="Example", phone="5000 0000",
            national_id="012345678901", gender="female", date_of_birth="1990-01-01",
            district="Maseru", employment_status="employed", next_of_kin=KIN,
            consent_to_share_profile=True, consent_to_credit_checks=True)


def registration(**changes):
    return CompanyClientRegistration(**{**BASE, **changes})


@pytest.mark.parametrize("changes", [
    dict(first_name="  "), dict(last_name="123"), dict(middle_name="---"),
    dict(phone="INVALIDX"), dict(phone="+26600000000"), dict(email="bad@"),
    dict(date_of_birth=date.today() + timedelta(days=2)), dict(date_of_birth="2001-02-29"),
    dict(national_id=None), dict(national_id="1234567"), dict(national_id="1234 678"),
    dict(national_id="00000000"), dict(passport_number="X"), dict(passport_number="AB!234"),
    dict(nationality=" "), dict(district="123"), dict(income_day=32), dict(income_day=1.5),
    dict(monthly_income="-1"), dict(monthly_income="0.001"), dict(monthly_income="NaN"),
    dict(monthly_income=10**13),
    *[dict(next_of_kin={**KIN, "phone": phone}) for phone in
      ("00000000", "50000000", "+266 (5000) 0000", "26650000000")],
    dict(next_of_kin={**KIN, "name": "123"}), dict(next_of_kin={**KIN, "relationship": "-"}),
])
def test_invalid_wizard_values(changes):
    with pytest.raises(ValidationError):
        registration(**changes)


def test_valid_values():
    payload = registration(income_day=31, monthly_income="1000.25")
    assert payload.first_name == "Palesa" and payload.phone == "50000000"
    assert payload.national_id == "012345678901"
    assert registration(national_id=None, passport_number=" AB1234 ").passport_number == "AB1234"


@pytest.fixture
def wizard(monkeypatch):
    db = Mock()
    db.query.return_value.filter.return_value.first.return_value = None
    context = NS(company_id=uuid4(), branch_id=uuid4())
    monkeypatch.setattr(service, "assert_branch_scope", Mock())
    monkeypatch.setattr(service, "active_company_account_opening_fee_configuration", Mock())
    monkeypatch.setattr(service, "find_person_by_national_id", Mock(return_value=None))
    monkeypatch.setattr(service, "_create_company_borrower_account", Mock())
    return db, context


@pytest.mark.parametrize("status", ["employed", "self_employed", "pensioner"])
@pytest.mark.parametrize("income,day", [(0, 20), (None, 20), (100, None)])
def test_new_income_required_before_writes(wizard, status, income, day):
    db, context = wizard
    payload = registration(temporary_password="Synthetic-only42", employment_status=status,
                           monthly_income=income, income_day=day)
    with pytest.raises(HTTPException) as err:
        service.create_assisted_company_client(db, payload=payload, context=context)
    assert err.value.status_code == 422 and "income" in err.value.detail
    assert not db.mock_calls


def test_link_does_not_require_reentering_income(wizard):
    db, context = wizard
    payload = registration()
    borrower = NS(id=uuid4(), consent_to_share_profile=True, consent_to_credit_checks=True)
    service.find_person_by_national_id.return_value = NS(
        user=NS(phone="+26650000000", borrower_profile=borrower),
        last_name=payload.last_name, date_of_birth=payload.date_of_birth)
    service.create_assisted_company_client(db, payload=payload, context=context)
    assert service._create_company_borrower_account.call_args.kwargs["source"] == "existing_borrower_link"
    db.add.assert_not_called()
    db.commit.assert_not_called()
