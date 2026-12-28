"""Step 6 uses synthetic inputs, dependency overrides and no database."""
import json
from types import SimpleNamespace as NS
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from database.schemas.company_clients import CompanyClientRegistration
from routers import company_clients as routes
from services import company_client_service as service


BASE = dict(first_name="Test", last_name="Example", gender="female", phone="50000000",
            district="Maseru", date_of_birth="1990-01-01", national_id="012345678901",
            employment_status="student", next_of_kin=dict(name="Contact", relationship="Sister", phone="50000001"),
            consent_to_share_profile=True, consent_to_credit_checks=True,
            registration_intent="new", temporary_password="Synthetic42!")


@pytest.mark.parametrize("field", ["consent_to_credit_checks", "consent_to_share_profile"])
@pytest.mark.parametrize("answer", [None, False, "true", 1, "yes"])
def test_only_explicit_consent(field, answer):
    values = dict(BASE)
    if answer is None:
        del values[field]
    else:
        values[field] = answer
    with pytest.raises(ValidationError):
        CompanyClientRegistration(**values)


@pytest.mark.parametrize("password", ["          ", "Test1234", "abcdefghij1", "ABCDEFGHIJ1",
                                      "NoDigitsHere", " Abcdefghi1", "Abcdefghi1 ",
                                      "Abcdefghi1" + chr(0), "Aa1" + "é" * 35])
def test_unsafe_password(password):
    with pytest.raises(ValidationError):
        CompanyClientRegistration(**{**BASE, "temporary_password": password})


def test_password_is_not_serialized_or_displayed():
    payload = CompanyClientRegistration(**{**BASE, "temporary_password": "Aa1" + "x" * 69})
    assert "temporary_password" not in payload.model_dump()
    assert payload.temporary_password not in repr(payload)


@pytest.mark.parametrize("multipart", [False, True])
@pytest.mark.parametrize("problem", ["missing", "declined", "password"])
def test_rejected_registration_does_not_echo_inputs_or_call_writer(monkeypatch, multipart, problem):
    db = Mock()
    writer = Mock(side_effect=AssertionError("unexpected writer"))
    monkeypatch.setattr(routes, "create_assisted_company_client", writer)
    monkeypatch.setattr(routes, "require_tenant_roles", Mock())
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[routes.get_db] = lambda: db
    app.dependency_overrides[routes.get_tenant_context] = lambda: NS()
    values = dict(BASE)
    if problem == "missing":
        del values["consent_to_credit_checks"]
    elif problem == "declined":
        values["consent_to_share_profile"] = False
    else:
        values["temporary_password"] = "bad-password"
    with TestClient(app) as client:
        if multipart:
            response = client.post("/company-clients/register-with-documents",
                data={"registration": json.dumps(values)}, files={"identity": ("demo.pdf", b"demo")})
        else:
            response = client.post("/company-clients", json=values)
    assert response.status_code == 422
    assert values["temporary_password"] not in response.text
    assert values["national_id"] not in response.text
    writer.assert_not_called()
    assert not db.mock_calls


def test_new_login_requires_change_before_first_write(monkeypatch):
    class StopBeforeInsert(Exception):
        pass

    db = Mock()
    db.add.side_effect = StopBeforeInsert
    for name in ("assert_branch_scope", "active_company_account_opening_fee_configuration",
                 "find_person_by_national_id", "_reserve_registration"):
        monkeypatch.setattr(service, name, Mock(return_value=None))
    monkeypatch.setattr(service, "registration_conflicts", Mock(return_value=[]))
    monkeypatch.setattr(service, "hash_password", Mock(return_value="synthetic-hash"))
    with pytest.raises(StopBeforeInsert):
        service.create_assisted_company_client(db, context=NS(branch_id=uuid4(), company_id=uuid4()),
                                              payload=CompanyClientRegistration(**BASE))
    user = db.add.call_args.args[0]
    assert user.must_change_password is True
    assert user.password_hash == "synthetic-hash"
    db.flush.assert_not_called()
    db.commit.assert_not_called()


def test_first_login_gate_and_password_change_with_in_memory_user(monkeypatch):
    from fastapi import HTTPException
    from core.access_control import get_current_active_user
    from routers import auth

    user = NS(is_active=True, must_change_password=True, password_hash="first-hash", phone="50000000")
    protected = NS(url=NS(path="/api/v1/company-clients"))
    change = NS(url=NS(path="/api/v1/auth/change-password"))
    with pytest.raises(HTTPException) as blocked:
        get_current_active_user(protected, user)
    assert blocked.value.status_code == 403
    assert blocked.value.detail["code"] == "PASSWORD_CHANGE_REQUIRED"
    assert get_current_active_user(change, user) is user

    db = Mock()
    monkeypatch.setattr(auth, "verify_password", lambda value, _: value == BASE["temporary_password"])
    monkeypatch.setattr(auth, "hash_password", Mock(return_value="updated-hash"))
    monkeypatch.setattr(auth, "revoke_all_sessions", Mock())
    monkeypatch.setattr(auth, "record_account_event", Mock())
    credentials = NS(current_password=BASE["temporary_password"], new_password=BASE["temporary_password"])
    with pytest.raises(HTTPException) as reuse:
        auth.change_password(credentials, change, user, db)
    assert reuse.value.status_code == 400 and user.must_change_password
    db.commit.assert_not_called()

    credentials.new_password = "FreshExample42!"
    auth.change_password(credentials, change, user, db)
    assert user.password_hash == "updated-hash" and user.must_change_password is False
    auth.revoke_all_sessions.assert_called_once_with(db, user)
    assert get_current_active_user(protected, user) is user


def test_wizard_link_never_sets_first_login_flag(monkeypatch):
    db = Mock()
    db.query.return_value.filter.return_value.first.return_value = None
    context = NS(company_id=uuid4(), branch_id=uuid4())
    payload = CompanyClientRegistration(**{**BASE, "registration_intent": "link", "temporary_password": None})
    borrower = NS(id=uuid4(), consent_to_share_profile=True, consent_to_credit_checks=True)
    user = NS(phone=payload.phone, password_hash="unchanged", must_change_password=False, borrower_profile=borrower)
    person = NS(user=user, last_name=payload.last_name, date_of_birth=payload.date_of_birth)
    monkeypatch.setattr(service, "assert_branch_scope", Mock())
    monkeypatch.setattr(service, "active_company_account_opening_fee_configuration", Mock(return_value=None))
    monkeypatch.setattr(service, "find_person_by_national_id", Mock(return_value=person))
    monkeypatch.setattr(service, "_create_company_borrower_account", Mock())
    monkeypatch.setattr(service, "hash_password", Mock(side_effect=AssertionError))
    service.create_assisted_company_client(db, payload=payload, context=context)
    assert user.password_hash == "unchanged" and user.must_change_password is False
    service.hash_password.assert_not_called()
    db.add.assert_not_called()
    db.commit.assert_not_called()
