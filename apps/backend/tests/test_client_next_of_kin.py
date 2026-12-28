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
            consent_to_share_profile=True, consent_to_credit_checks=True,
            gender="male", date_of_birth="1990-01-01", district="Maseru",
            employment_status="employed", national_id="012345678901")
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


@pytest.mark.parametrize("invalid", [None, {}, {**KIN, "phone": "short"}, {**KIN, "name": "  "},
                                     {**KIN, "relationship": ""}])
def test_profile_update_rejects_clear_or_incomplete_contact(invalid):
    from database.schemas.company_clients import CompanyClientProfileUpdate

    with pytest.raises(ValidationError):
        CompanyClientProfileUpdate(next_of_kin=invalid)
    assert "next_of_kin" not in CompanyClientProfileUpdate(district="Maseru").model_dump(exclude_unset=True)


def test_branch_officer_can_add_and_update_kin_on_scoped_account(monkeypatch):
    from fastapi import HTTPException
    from routers import company_clients as router
    from database.models.enums import UserRole
    from database.schemas.company_clients import CompanyClientProfileUpdate

    db = MagicMock()
    role = UserRole.LOAN_OFFICER
    ctx = SimpleNamespace(company_id=uuid4(), branch_id=uuid4(), user=SimpleNamespace(id=uuid4()),
                          is_platform_admin=False, role=role, staff=SimpleNamespace(role=role))
    user = SimpleNamespace(person=SimpleNamespace(), phone="50000000", is_verified=True)
    account = SimpleNamespace(id=uuid4(), borrower_id=uuid4(), company_id=ctx.company_id,
                              branch_id=ctx.branch_id, next_of_kin=None, borrower=SimpleNamespace(user=user))
    lookup = MagicMock(return_value=account)
    monkeypatch.setattr(router, "company_client_or_404", lookup)
    monkeypatch.setattr(router, "get_company_client_profile", lambda **kwargs: account.next_of_kin)

    def save(contact):
        return router.update_company_client_profile(
            account.id, CompanyClientProfileUpdate(next_of_kin=contact), db, ctx,
        )

    first = save({**KIN, "address": "Example Street"})
    lookup.assert_called_once_with(db, account_id=account.id, company_id=ctx.company_id)
    assert first["phone"] == "+26650000001"
    assert save({**KIN, "name": "New Contact"})["address"] == "Example Street"
    updated = save({**KIN, "name": "New Contact", "phone": "50000002", "address": None})
    assert updated == dict(name="New Contact", relationship="Sister", phone="50000002")
    assert user.phone == "50000000" and user.is_verified
    audit = db.add.call_args.args[0]
    assert audit.changed_fields == ["next_of_kin"]
    assert audit.after_data["next_of_kin"]["fields"] == ["address", "phone"]
    assert "50000002" not in str(audit.after_data)
    assert "Example Street" not in str(audit.before_data)
    with pytest.raises(HTTPException) as unchanged:
        save(updated)
    assert unchanged.value.status_code == 400
    ctx.branch_id = uuid4()
    with pytest.raises(HTTPException) as denied:
        save(KIN)
    assert denied.value.status_code == 403
    assert db.commit.call_count == 3
    assert account.next_of_kin == updated


def test_new_loan_kin_read_is_scoped_and_read_only():
    from fastapi import HTTPException, Response
    from database.models.enums import UserRole
    from routers.company_clients import get_loan_next_of_kin

    db = MagicMock()
    borrower_id, branch_id = uuid4(), uuid4()
    ctx = SimpleNamespace(company_id=uuid4(), branch_id=branch_id, is_platform_admin=False,
                          staff=SimpleNamespace(role=UserRole.LOAN_OFFICER))
    query = db.query.return_value.filter_by
    account = SimpleNamespace(next_of_kin=KIN, branch_id=branch_id)
    query.return_value.first.return_value = account
    response = Response()
    assert get_loan_next_of_kin(borrower_id, response, db, ctx) == KIN
    query.assert_called_once_with(company_id=ctx.company_id, borrower_id=borrower_id, status="active")
    assert "no-store" in response.headers["Cache-Control"]
    account.next_of_kin = None
    assert get_loan_next_of_kin(borrower_id, response, db, ctx) is None
    account.branch_id = uuid4()
    with pytest.raises(HTTPException) as denied:
        get_loan_next_of_kin(borrower_id, response, db, ctx)
    assert denied.value.status_code == 403
    query.return_value.first.return_value = None
    with pytest.raises(HTTPException) as missing:
        get_loan_next_of_kin(borrower_id, response, db, ctx)
    assert missing.value.status_code == 404
    db.commit.assert_not_called()
    db.add.assert_not_called()


def test_loan_contact_staged_once_scoped_and_protected_against_stale_forms():
    from fastapi import HTTPException
    from database.models.enums import UserRole
    from database.schemas.company_clients import LoanKinChange
    from services.loan_next_of_kin import stage_loan_contact

    db = MagicMock()
    borrower = uuid4()
    ctx = SimpleNamespace(company_id=uuid4(), branch_id=uuid4(), is_platform_admin=False,
                          user=SimpleNamespace(id=uuid4()), role=UserRole.LOAN_OFFICER,
                          staff=SimpleNamespace(role=UserRole.LOAN_OFFICER))
    account = SimpleNamespace(id=uuid4(), branch_id=ctx.branch_id, next_of_kin=None)
    query = db.query.return_value.filter_by
    query.return_value.populate_existing.return_value.with_for_update.return_value.first.return_value = account
    change = LoanKinChange(expected=None, contact=KIN)
    stage_loan_contact(db, ctx, borrower, change)
    query.assert_called_once_with(company_id=ctx.company_id, borrower_id=borrower, status="active")
    assert account.next_of_kin["phone"] == "+26650000001"
    assert "Example Contact" not in str(db.add.call_args.args[0].after_data)
    stage_loan_contact(db, ctx, borrower, change)
    db.add.assert_called_once()
    edit = LoanKinChange(expected=account.next_of_kin, contact={**KIN, "name": "New Contact"})
    stage_loan_contact(db, ctx, borrower, edit, account_id=account.id)
    assert account.next_of_kin["name"] == "New Contact"
    for code, branch, target in [(409, ctx.branch_id, account.id), (404, ctx.branch_id, uuid4()),
                                 (403, uuid4(), account.id)]:
        account.branch_id = branch
        with pytest.raises(HTTPException) as err:
            stage_loan_contact(db, ctx, borrower, change, account_id=target)
        assert err.value.status_code == code
    assert db.add.call_count == 2
    assert account.next_of_kin["name"] == "New Contact"
    db.commit.assert_not_called()


@pytest.mark.parametrize("invalid", [{"application_type": "top_up"}, {"status": "submitted"},
                                      {"borrower_id": uuid4()}, {"channel": "other"}])
def test_loan_contact_requires_matching_new_draft(monkeypatch, invalid):
    from fastapi import HTTPException
    from routers import origination

    borrower = uuid4()
    application = dict(application_type="new_loan", borrower_id=borrower, status="draft",
                       channel="credit_origination", loan_id=None)
    monkeypatch.setattr(origination, "require_tenant_roles", MagicMock())
    monkeypatch.setattr(origination, "_application", MagicMock(return_value=SimpleNamespace(**{**application, **invalid})))
    change = origination.AssessmentKinChange(expected=None, contact=KIN, application_id=uuid4())
    db = MagicMock()
    with pytest.raises(HTTPException) as err:
        origination.put_financial_profile(borrower, SimpleNamespace(kin_change=change), db, MagicMock())
    assert err.value.status_code == 409
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_assessment_and_profile_share_the_validated_contact(monkeypatch):
    from database.models.enums import UserRole
    from routers import origination

    borrower, branch = uuid4(), uuid4()
    ctx = SimpleNamespace(company_id=uuid4(), branch_id=branch, is_platform_admin=False,
                          user=SimpleNamespace(id=uuid4()), role=UserRole.LOAN_OFFICER,
                          staff=SimpleNamespace(role=UserRole.LOAN_OFFICER))
    db = MagicMock()
    account = SimpleNamespace(id=uuid4(), branch_id=branch, next_of_kin=None)
    query = db.query.return_value.filter_by.return_value
    query.populate_existing.return_value.with_for_update.return_value.first.return_value = account
    application = SimpleNamespace(application_type="new_loan", borrower_id=borrower, status="draft",
                                  channel="credit_origination", loan_id=None)
    lookup = MagicMock(return_value=application)
    monkeypatch.setattr(origination, "_application", lookup)
    save = MagicMock()
    monkeypatch.setattr(origination, "save_financial_profile", save)
    change = origination.AssessmentKinChange(expected=None, contact=KIN, application_id=uuid4())
    payload = SimpleNamespace(kin_change=change, kyc=SimpleNamespace(next_of_kin={}))
    origination.put_financial_profile(borrower, payload, db, ctx)
    lookup.assert_called_once_with(db, context=ctx, application_id=change.application_id, lock=True)
    assert save.call_args.kwargs["payload"].kyc.next_of_kin == account.next_of_kin
    assert account.next_of_kin["phone"] == "+26650000001"
    db.commit.assert_not_called()
