"""Synthetic staff registrations. No production files or accounts."""
import asyncio
import io
import json
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException, UploadFile
from starlette.datastructures import Headers

from database.models.enums import UserRole
from routers import company_clients as route
from services import file_service


BASE = dict(first_name="Sample", last_name="Borrower", phone="50000000",
            consent_to_share_profile=True, consent_to_credit_checks=True,
            gender="male", date_of_birth="1990-01-01", district="Maseru",
            employment_status="employed", national_id="123456789012", passport_number="TEST123",
            next_of_kin=dict(name="Sample Contact", relationship="Sister", phone="50000001"))


def pdf(content=b"%PDF-1.4\n%%EOF"):
    return UploadFile(io.BytesIO(content), filename="synthetic.pdf",
                      headers=Headers({"content-type": "application/pdf"}))


@pytest.fixture
def registration(monkeypatch):
    db, storage = MagicMock(), MagicMock()
    storage.provider = "local"
    ctx = SimpleNamespace(company_id=uuid4(), branch_id=uuid4(), is_platform_admin=False,
                          user=SimpleNamespace(id=uuid4()), role=UserRole.LOAN_OFFICER,
                          staff=SimpleNamespace(role=UserRole.LOAN_OFFICER))
    account = SimpleNamespace(id=uuid4(), branch_id=ctx.branch_id)
    create = MagicMock(return_value=account)
    monkeypatch.setattr(route, "create_assisted_company_client", create)
    monkeypatch.setattr(route, "_client_read", lambda a: a.id)
    monkeypatch.setattr(route, "get_storage", lambda: storage)
    monkeypatch.setattr(file_service, "get_storage", lambda: storage)
    monkeypatch.setattr(file_service, "_scan_content", lambda data: "clean")
    monkeypatch.setattr(file_service, "encrypt_file_bytes", lambda data: (b"encrypted", "nonce", "version"))

    def submit(**args):
        opts = dict(registration=json.dumps(BASE), identity_type="national_id", identity=None,
                    payslip=None, bank_statement=None, db=db, context=ctx)
        return asyncio.run(route.register_with_documents(**{**opts, **args}))

    return submit, create, account, ctx, db, storage


@pytest.mark.parametrize("kind", ["passport", "national_id"])
def test_all_files_follow_new_account_and_commit_together(registration, kind):
    submit, create, account, ctx, db, storage = registration
    assert submit(identity_type=kind, identity=pdf(), payslip=pdf(), bank_statement=pdf()) == account.id
    assert create.call_args.kwargs["commit"] is False
    assert storage.put.call_count == 3
    files = [call.args[0] for call in db.add.call_args_list]
    assert [f.category for f in files] == ["borrower_" + kind, "borrower_payslip", "borrower_bank_statement"]
    for f in files:
        assert f.company_id == ctx.company_id and f.branch_id == ctx.branch_id
        assert f.is_confidential and f.visibility == "private"
        assert f.linked_entity_type == "company_borrower_account" and f.linked_entity_id == str(account.id)
    db.commit.assert_called_once()
    storage.delete.assert_not_called()


def test_single_optional_attachment(registration):
    submit, _, _, _, db, _ = registration
    submit(bank_statement=pdf())
    assert db.add.call_args.args[0].category == "borrower_bank_statement"
    db.commit.assert_called_once()


def test_bad_documents_rejected_before_opening_account(registration):
    submit, create, _, _, db, _ = registration
    for args in [dict(identity=pdf(b"not a PDF")), dict(identity=pdf(), identity_type="other"),
                 dict(registration=json.dumps({**BASE, "national_id": None}), identity=pdf()),
                 dict(registration="invalid", payslip=pdf())]:
        with pytest.raises(HTTPException) as error:
            submit(**args)
        assert error.value.status_code in (415, 422)
    create.assert_not_called()
    db.commit.assert_not_called()


def test_failed_second_write_rolls_back_and_cleans_storage(registration):
    submit, _, _, _, db, storage = registration
    db.flush.side_effect = [None, RuntimeError("failed")]
    with pytest.raises(RuntimeError):
        submit(identity=pdf(), payslip=pdf())
    db.rollback.assert_called_once()
    db.commit.assert_not_called()
    assert [c.args[0] for c in storage.delete.call_args_list] == [c.args[0] for c in storage.put.call_args_list]
    assert storage.delete.call_count == 2


def test_other_branch_rejected(registration):
    submit, _, account, _, db, storage = registration
    account.branch_id = uuid4()
    with pytest.raises(HTTPException) as error:
        submit(payslip=pdf())
    assert error.value.status_code == 403
    storage.put.assert_not_called()
    db.commit.assert_not_called()
