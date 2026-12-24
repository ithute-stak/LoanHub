from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from database.schemas.company_clients import NewLoanDocuments
from services import new_loan_documents as service


TODAY = date(2026, 12, 24)


def evidence(kind, **overrides):
    attrs = dict(id=uuid4(), category="borrower_" + kind, checksum_sha256=str(uuid4()),
                 non_expiring=None, expires_on=None)
    return SimpleNamespace(**{**attrs, **overrides})


def bundle():
    files = [evidence("payslip"), evidence("bank_statement"), evidence("national_id", expires_on=TODAY)]
    docs = NewLoanDocuments(payslip=files[0].id, bank_statement=files[1].id, identity=files[2].id)
    return files, docs


def test_valid_through_expiry_and_permanent_id_reusable():
    files, docs = bundle()
    assert service._validate(files, docs, TODAY)["identity"] is files[2]
    files[2].expires_on = None
    files[2].non_expiring = True
    files[2].category = "borrower_passport"
    assert service._validate(files, docs, TODAY)["identity"] is files[2]


@pytest.mark.parametrize("expiry", [None, TODAY - timedelta(days=1)])
def test_unknown_or_expired_identity_requires_action(expiry):
    files, docs = bundle()
    files[2].expires_on = expiry
    with pytest.raises(HTTPException) as error:
        service._validate(files, docs, TODAY)
    assert error.value.status_code == 409


@pytest.mark.parametrize("index", [0, 1, 2])
def test_ineligible_missing_or_foreign_file(index):
    files, docs = bundle()
    files.pop(index)
    with pytest.raises(HTTPException):
        service._validate(files, docs, TODAY)


def test_cannot_swap_categories_or_use_same_file_twice():
    files, docs = bundle()
    with pytest.raises(HTTPException):
        service._validate(files, None, TODAY)
    with pytest.raises(HTTPException):
        service._validate(files, docs.model_copy(update={"payslip": docs.bank_statement}), TODAY)
    files[1].checksum_sha256 = files[0].checksum_sha256
    with pytest.raises(HTTPException):
        service._validate(files, docs, TODAY)


def test_review_requires_one_expiry_choice_and_cannot_extend_expired_file(monkeypatch):
    db = MagicMock()
    files, docs = bundle()
    monkeypatch.setattr(service, "_account", MagicMock())
    monkeypatch.setattr(service, "_available", MagicMock(return_value=files))
    monkeypatch.setattr(service, "_today", lambda: TODAY + timedelta(days=1))
    for choice in ({}, {"expires_on": TODAY, "non_expiring": True}, {"non_expiring": True}):
        with pytest.raises(HTTPException):
            service.review_identity(db, MagicMock(), uuid4(), service.IdentityReview(file_id=docs.identity, **choice))
    db.commit.assert_not_called()


def test_application_and_documents_use_same_transaction(monkeypatch):
    db = MagicMock()
    files, docs = bundle()
    app = SimpleNamespace(id=uuid4(), company_id=uuid4(), borrower_id=uuid4())
    account = SimpleNamespace(id=uuid4(), company_id=app.company_id)
    monkeypatch.setattr(service, "_account", MagicMock(return_value=account))
    monkeypatch.setattr(service, "_available", MagicMock(return_value=files))
    monkeypatch.setattr(service, "_today", lambda: TODAY)
    service.attach_documents(db, MagicMock(), app, docs, account_id=account.id)
    rows = db.execute.call_args.args[1]
    assert {r["file"] for r in rows} == set(docs.model_dump().values())
    assert all(r["application"] == app.id and r["account"] == account.id for r in rows)
    db.commit.assert_not_called()
