"""Exercise registration with synthetic objects only, without a database."""
from copy import deepcopy
from datetime import date
from types import SimpleNamespace as NS
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from services import company_client_service as service


@pytest.fixture
def link(monkeypatch):
    borrower = NS(id=uuid4(), consent_to_share_profile=True, consent_to_credit_checks=True,
                  employment_status="self_employed", employer_name="Original", monthly_income=567,
                  income_day=12, employment_type="trade", job_title="Owner", employer_group_id=None)
    person = NS(user=NS(phone="+26650000000", borrower_profile=borrower, password_hash="unchanged"),
                date_of_birth=date(1990, 2, 1), last_name="Example")
    payload = NS(branch_id=None, national_id="synthetic", passport_number=None,
                 date_of_birth=person.date_of_birth, last_name=" EXAMPLE ", phone="50000000",
                 email=None, temporary_password="ignored password", employment_status="employed",
                 employment_type="government", employer_group_id=uuid4(), new_employer_group=None,
                 job_title="Different", monthly_income=999, income_day=28, cdas_employee_number="OTHER",
                 bank_account=object(), external_debts=[object()], existing_loan_total=200,
                 has_existing_loans=True, consent_to_share_profile=True, consent_to_credit_checks=True,
                 next_of_kin=NS(model_dump=lambda **kw: {"name": "Company contact"}))
    context = NS(company_id=uuid4(), branch_id=uuid4(), user=NS(id=uuid4()))
    db = Mock()
    db.query.return_value.filter.return_value.first.return_value = None
    monkeypatch.setattr(service, "find_person_by_national_id", lambda *args: person)
    monkeypatch.setattr(service, "assert_branch_scope", lambda *args: None)
    monkeypatch.setattr(service, "active_company_account_opening_fee_configuration", lambda *a, **kw: None)
    create = Mock(return_value=object())
    monkeypatch.setattr(service, "_create_company_borrower_account", create)
    for name in ("resolve_employer_group", "save_assisted_external_debts",
                 "_save_assisted_banking_profile", "_save_assisted_cdas_payroll_profile", "hash_password"):
        monkeypatch.setattr(service, name, Mock(side_effect=AssertionError(name)))
    return db, payload, context, person, create


@pytest.mark.parametrize("options", [{}, {"commit": False}, {"preserve_existing": True}])
def test_all_link_paths_preserve_existing_data(link, options):
    db, payload, context, person, create = link
    before = deepcopy(person)
    result = service.create_assisted_company_client(db, payload=payload, context=context, **options)
    assert result is create.return_value
    assert person == before
    create.assert_called_once_with(
        db, borrower=person.user.borrower_profile, branch_id=context.branch_id, context=context,
        source="existing_borrower_link", fee_config=None,
        next_of_kin={"name": "Company contact"}, commit=options.get("commit", True),
    )
    db.add.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize("field,value", [
    ("phone", "50000001"), ("last_name", "Other"), ("date_of_birth", date(1991, 2, 1)),
    ("consent_to_credit_checks", False), ("consent_to_share_profile", False),
    ("stored_share", False), ("stored_credit", False), ("duplicate", True), ("profile", None),
])
def test_failed_link_does_not_write(link, field, value):
    db, payload, context, person, create = link
    if field == "stored_share":
        person.user.borrower_profile.consent_to_share_profile = value
    elif field == "stored_credit":
        person.user.borrower_profile.consent_to_credit_checks = value
    elif field == "duplicate":
        db.query.return_value.filter.return_value.first.return_value = (uuid4(),)
    elif field == "profile":
        person.user.borrower_profile = None
    else:
        setattr(payload, field, value)
    before = deepcopy(person)
    with pytest.raises(HTTPException) as exc:
        service.create_assisted_company_client(db, payload=payload, context=context)
    assert exc.value.status_code == 409
    assert person == before
    create.assert_not_called()
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_concurrent_duplicate_rolls_back(link):
    db, payload, context, person, create = link
    before = deepcopy(person)
    create.side_effect = IntegrityError("duplicate", {}, Exception())
    with pytest.raises(HTTPException) as exc:
        service.create_assisted_company_client(db, payload=payload, context=context, commit=False)
    assert exc.value.status_code == 409
    db.rollback.assert_called_once()
    assert person == before
