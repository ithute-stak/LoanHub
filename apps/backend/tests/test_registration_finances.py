"""Registration validation only. Synthetic inputs, no database or service calls."""
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from database.schemas.company_clients import CompanyClientRegistration

BASE = dict(first_name="Test", last_name="Borrower", phone="50000000", gender="female",
            district="Maseru", date_of_birth="1990-01-01", national_id="012345678901",
            employment_status="student", registration_intent="new", temporary_password="Synthetic42!",
            consent_to_share_profile=True, consent_to_credit_checks=True,
            next_of_kin=dict(name="Demo Contact", relationship="Sibling", phone="50000001"))
BANK = dict(account_holder="  Test Borrower  ", bank_name="FNB", account_number="6123 4567 890")
DEBT = dict(creditor="Test Lender", started_on="2023-01-01", original_amount="1000.00",
            current_balance="600.00", installment_amount="100.00", total_installments=10,
            installments_paid=4, remaining_installments=6, account_reference="ABC-01")


def wizard(**kwargs):
    return CompanyClientRegistration(**{**BASE, **kwargs})


def test_cash_only_and_preserved_link():
    assert wizard().bank_account is None
    link = wizard(registration_intent="link", temporary_password=None, has_existing_loans=True)
    assert link.has_existing_loans and link.bank_account is None


@pytest.mark.parametrize("name,number,code", [
    ("FNB", "6123 4567 890", "280061"), ("NB", "01234567890", "390161"),
    ("PB", "1012345678901", "500100"), ("STD", "9012345678901", "060667"),
])
def test_supported_banks(name, number, code):
    bank = wizard(bank_account={**BANK, "bank_name": name, "account_number": number,
                                "currency": "ZAR", "branch_code": "wrong"}).bank_account
    assert bank.account_number == number.replace(" ", "")
    assert bank.branch_code == code and bank.account_holder == "Test Borrower"
    assert bank.verification_status == "unverified"


@pytest.mark.parametrize("change", [
    dict(account_holder="  "), dict(account_holder="123"), dict(account_number=None),
    dict(bank_name="NB", account_number="00000000000"), dict(bank_name="NB"),
    dict(account_number="612a34567890"), dict(account_number="6123456789"),
    dict(currency="XYZ"), dict(account_type="other"), dict(id=uuid4()),
    dict(verification_status="verified"), dict(verification_reference="unexpected"),
])
def test_reject_incomplete_or_preverified_account(change):
    with pytest.raises(ValidationError):
        wizard(bank_account={**BANK, **change})


@pytest.mark.parametrize("change", [
    dict(creditor="  "), dict(started_on=None), dict(started_on="2999-01-01"),
    dict(next_due_date="2022-12-31"), dict(original_amount="0"), dict(current_balance="-1"),
    dict(original_amount="0.001"), dict(current_balance="NaN"), dict(installment_amount=0),
    dict(remaining_installments=0), dict(remaining_installments=5), dict(remaining_installments=7),
    dict(total_installments=0), dict(total_installments=5001), dict(installments_paid=1.5),
    dict(current_balance=0), dict(status="settled"), dict(status="settled", current_balance=0),
    dict(status="settled", current_balance=0, remaining_installments=0, next_due_date="2024-01-01"),
])
def test_inconsistent_schedule(change):
    with pytest.raises(ValidationError):
        wizard(external_debts=[{**DEBT, **change}])


def test_repeated_reference_only_for_same_lender():
    other = {**DEBT, "creditor": " TEST   LENDER ", "account_reference": " abc-01 "}
    with pytest.raises(ValidationError):
        wizard(external_debts=[DEBT, other])
    assert wizard(external_debts=[DEBT, {**other, "creditor": "Another"}]).existing_loan_total == 1200


def test_authoritative_total_and_closed_loans():
    settled = {**DEBT, "account_reference": None, "status": "settled",
               "current_balance": 0, "remaining_installments": 0}
    written_off = {**DEBT, "account_reference": None, "status": "written_off"}
    rows = [{**DEBT, "current_balance": "0.10"},
            {**DEBT, "current_balance": "0.20", "account_reference": None}, settled, written_off]
    payload = wizard(external_debts=rows, existing_loan_total=123, has_existing_loans=False)
    assert payload.existing_loan_total == Decimal("0.30") and payload.has_existing_loans
    assert not wizard(external_debts=[settled, written_off]).has_existing_loans
    with pytest.raises(ValidationError):
        wizard(existing_loan_total=500, has_existing_loans=True)


def test_monthly_amount_limit_before_insert(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from fastapi import HTTPException
    from services import company_client_service as service

    db = Mock()
    for name in ("assert_branch_scope", "active_company_account_opening_fee_configuration",
                 "find_person_by_national_id"):
        monkeypatch.setattr(service, name, Mock(return_value=None))
    payload = wizard(external_debts=[{**DEBT, "installment_amount": "3000000000000",
                                      "installment_frequency": "weekly"}])
    with pytest.raises(HTTPException) as error:
        service.create_assisted_company_client(db, payload=payload,
            context=SimpleNamespace(branch_id=uuid4(), company_id=uuid4()))
    assert error.value.status_code == 422 and "Monthly installment" in error.value.detail
    assert not db.mock_calls


def test_per_loan_rounding_matches_review():
    from services.company_client_service import normalized_monthly_debt_installment as monthly

    assert monthly(100, "quarterly") * 2 == Decimal("66.66")
    assert monthly(5000, "quarterly") == Decimal("1666.66")
    assert monthly(5000, "fortnightly") == Decimal("10833.34")
