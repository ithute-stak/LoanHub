"""Read-only registration preflight and save guards. No actual records."""
from types import SimpleNamespace as NS
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response
from pydantic import ValidationError

from database.schemas.company_clients import CompanyClientRegistration, RegistrationContactCheck
from routers import company_clients as routes
from services import company_client_service as service


def payload(**changes):
    base = dict(first_name="Test", last_name="Example", phone="50000000", national_id="012345678901",
                consent_to_share_profile=True, consent_to_credit_checks=True,
                gender="female", date_of_birth="1990-01-01", district="Maseru", employment_status="student",
                temporary_password="Synthetic-only42", registration_intent="new",
                next_of_kin=dict(name="Test Contact", relationship="Sister", phone="50000001"))
    return CompanyClientRegistration(**{**base, **changes})


@pytest.fixture
def wizard(monkeypatch):
    db = Mock()
    db.scalar.return_value = True
    context = NS(company_id=uuid4(), branch_id=uuid4())
    monkeypatch.setattr(service, "assert_branch_scope", Mock())
    monkeypatch.setattr(service, "active_company_account_opening_fee_configuration", Mock())
    monkeypatch.setattr(service, "find_person_by_national_id", Mock(return_value=None))
    monkeypatch.setattr(service, "_create_company_borrower_account", Mock(side_effect=AssertionError))
    yield db, context
    db.add.assert_not_called()
    db.flush.assert_not_called()
    db.commit.assert_not_called()
    service._create_company_borrower_account.assert_not_called()


@pytest.mark.parametrize("phone", ["50000000", "+266 5000-0000", "26650000000"])
def test_check_returns_only_field_names(wizard, monkeypatch, phone):
    db, context = wizard
    auth = Mock()
    monkeypatch.setattr(routes, "require_tenant_roles", auth)
    db.execute.return_value.mappings.return_value.one.return_value = dict(phone=True, email=False, passport_number=True)
    response = Response()
    check = RegistrationContactCheck(phone=phone, email="test@example.com", passport_number="AB1234")
    assert routes.check_registration_contacts(check, response, db, context) == {"conflicts": ["phone", "passport_number"]}
    auth.assert_called_once_with(context, routes.LENDING_ROLES)
    assert response.headers["cache-control"] == "no-store"
    assert db.execute.call_args.args[1]["phones"] == ["50000000", "26650000000"]
    assert str(db.execute.call_args.args[0]).strip().startswith("SELECT")
    db.scalar.assert_not_called()


def test_denied_check_never_queries(wizard, monkeypatch):
    db, context = wizard
    monkeypatch.setattr(routes, "require_tenant_roles", Mock(side_effect=HTTPException(403)))
    with pytest.raises(HTTPException):
        routes.check_registration_contacts(RegistrationContactCheck(phone="50000000"), Response(), db, context)
    db.execute.assert_not_called()


def test_no_unrelated_fields():
    with pytest.raises(ValidationError):
        RegistrationContactCheck(phone="50000000", temporary_password="not-needed")


@pytest.mark.parametrize("field", ["phone", "email", "passport_number"])
def test_conflict_on_submit_even_if_preview_was_clear(wizard, field):
    db, context = wizard
    db.execute.return_value.mappings.return_value.one.return_value = {field: True}
    with pytest.raises(HTTPException) as exc:
        service.create_assisted_company_client(db, context=context,
            payload=payload(email="test@example.com", passport_number="AB12345"))
    assert exc.value.status_code == 409 and field in exc.value.detail
    assert db.scalar.called


@pytest.mark.parametrize("intent,results", [("link", [None]), ("new", [object()]), ("new", [None, object()])])
def test_intent_does_not_change_when_identity_changes(wizard, intent, results):
    db, context = wizard
    service.find_person_by_national_id.side_effect = results
    with pytest.raises(HTTPException) as exc:
        service.create_assisted_company_client(db, context=context, payload=payload(registration_intent=intent))
    assert exc.value.status_code == 409


def test_concurrent_submission_is_refused(wizard):
    db, context = wizard
    db.scalar.return_value = False
    with pytest.raises(HTTPException) as exc:
        service.create_assisted_company_client(db, context=context, payload=payload())
    assert exc.value.status_code == 409
    db.execute.assert_not_called()
