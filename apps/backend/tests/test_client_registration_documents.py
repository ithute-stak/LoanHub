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


def test_statement_only_for_non_government(registration):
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
        submit(identity=pdf(), bank_statement=pdf())
    db.rollback.assert_called_once()
    db.commit.assert_not_called()
    assert [c.args[0] for c in storage.delete.call_args_list] == [c.args[0] for c in storage.put.call_args_list]
    assert storage.delete.call_count == 2


def test_other_branch_rejected(registration):
    submit, _, account, _, db, storage = registration
    account.branch_id = uuid4()
    with pytest.raises(HTTPException) as error:
        submit(bank_statement=pdf())
    assert error.value.status_code == 403
    storage.put.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize("filename,mime,content,code", [
    ("sample.pdf", "application/pdf", b"", 422),
    ("sample.pdf", "application/pdf", b"%PDF-1.4\nmissing end", 422),
    ("sample.jpg", "image/jpeg", b"\xff\xd8\xffincomplete", 422),
    ("sample.png", "image/png", b"\x89PNG\r\n\x1a\nincomplete", 422),
    ("sample.jpg", "image/jpeg", b"%PDF-1.4\n%%EOF", 415),
    ("sample.pdf", "image/png", b"%PDF-1.4\n%%EOF", 415),
    ("sample.exe", "application/pdf", b"%PDF-1.4\n%%EOF", 415),
])
def test_invalid_last_attachment_stops_all_writes(registration, filename, mime, content, code):
    submit, create, _, _, db, storage = registration
    upload = UploadFile(io.BytesIO(content), filename=filename, headers=Headers({"content-type": mime}))
    with pytest.raises(HTTPException) as exc:
        submit(identity=pdf(), payslip=pdf(), bank_statement=upload)
    assert exc.value.status_code == code
    assert "Bank statement" in exc.value.detail
    assert filename not in exc.value.detail
    create.assert_not_called()
    db.add.assert_not_called()
    db.commit.assert_not_called()
    storage.put.assert_not_called()


def test_size_limit_applies_before_registration_even_when_declared_size_is_wrong(registration, monkeypatch):
    submit, create, _, _, db, storage = registration
    monkeypatch.setattr(route.settings, "FILE_MAX_UPLOAD_MB", 1)
    upload = pdf(b"%PDF-" + b"x" * 1024**2 + b"%%EOF")
    upload.size = 1
    with pytest.raises(HTTPException) as exc:
        submit(payslip=upload, bank_statement=pdf())
    assert exc.value.status_code == 413 and "Payslip" in exc.value.detail
    create.assert_not_called()
    db.commit.assert_not_called()
    storage.put.assert_not_called()


@pytest.mark.parametrize("kind", ["PNG", "JPEG", "PDF"])
def test_preflight_preserves_complete_bytes(kind):
    from PIL import Image

    data = io.BytesIO()
    Image.new("RGB", (16, 12), "navy").save(data, format=kind)
    raw = data.getvalue()
    upload = UploadFile(io.BytesIO(raw), filename="synthetic." + kind.lower(),
                        headers=Headers({"content-type": "application/octet-stream"}))
    asyncio.run(route._preflight_registration_file("passport", upload))
    assert upload.file.tell() == 0
    assert upload.file.read() == raw


@pytest.mark.parametrize("field", ["identity", "payslip", "bank_statement", "identity_type", "registration"])
def test_ambiguous_multipart_fields_are_rejected_before_writer(registration, field):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    _, create, _, ctx, db, storage = registration
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[route.get_db] = lambda: db
    app.dependency_overrides[route.get_tenant_context] = lambda: ctx
    part = ("example.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")
    parts = [("registration", (None, json.dumps(BASE))), ("identity_type", (None, "national_id")),
             ("identity", part), ("payslip", part), ("bank_statement", part)]
    parts.append((field, dict(parts)[field]))
    with TestClient(app) as client:
        response = client.post("/company-clients/register-with-documents", files=parts)
    assert response.status_code == 422
    assert "only one" in response.text
    assert BASE["national_id"] not in response.text
    create.assert_not_called()
    db.commit.assert_not_called()
    storage.put.assert_not_called()


def test_single_scan_reaches_private_storage_once_through_http(registration, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    _, create, account, ctx, db, storage = registration
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[route.get_db] = lambda: db
    app.dependency_overrides[route.get_tenant_context] = lambda: ctx
    result = dict(BASE, created_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z",
                  id=account.id, account_reference="TEST", company_id=ctx.company_id,
                  branch_id=ctx.branch_id, borrower_id=uuid4(), user_id=uuid4(), opened_by_user_id=None,
                  source="assisted_registration", status="active", opening_fee_amount=0,
                  opening_fee_currency="LSL", opening_fee_status="not_required", opening_fee_payment_id=None,
                  middle_name=None, full_name="Sample Borrower", email=None, town_or_village=None,
                  physical_address=None, employer_name=None, job_title=None, monthly_income=None,
                  has_existing_loans=False, existing_loan_total=0, is_login_active=True)
    monkeypatch.setattr(route, "_client_read", lambda _: result)
    values = dict(BASE, registration_intent="new", temporary_password="SyntheticOnly42!",
                  employment_status="student")
    with TestClient(app) as client:
        response = client.post("/company-clients/register-with-documents",
            data={"registration": json.dumps(values), "identity_type": "national_id"},
            files={"bank_statement": ("bank.pdf", b"%PDF-1.4\n%%EOF", "application/pdf"),
                   "identity": ("scan.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")})
    assert response.status_code == 201
    assert response.json()["id"] == str(account.id)
    assert values["temporary_password"] not in response.text
    create.assert_called_once()
    assert storage.put.call_count == 2
    db.commit.assert_called_once()
    assert db.add.call_args_list[0].args[0].category == "borrower_national_id"
    assert db.add.call_args.args[0].visibility == "private"


def test_receipt_saved_once_with_account(registration):
    submit, create, account, ctx, db, storage = registration
    request_id = uuid4()
    db.scalar.return_value = True
    first = db.query.return_value.filter.return_value.first
    first.return_value = None

    def save():
        return submit(registration=json.dumps({**BASE, "registration_request_id": str(request_id)}),
                      bank_statement=pdf())

    assert save() == account.id
    receipt = db.add.call_args.args[0]
    assert receipt.record_id == account.id and receipt.request_id == str(request_id)
    assert receipt.user_id == ctx.user.id and receipt.company_id == ctx.company_id
    assert create.call_args.kwargs["commit"] is False
    account.account_reference = "TEST"
    first.side_effect = [receipt, account, receipt, account]
    with pytest.raises(HTTPException) as error:
        save()
    assert error.value.detail["code"] == "CHECK_REGISTRATION_STATUS"
    create.assert_called_once()
    db.commit.assert_called_once()
    assert storage.put.call_count == 1
    response = route.Response()
    payload = route.RegistrationStatusRequest(registration_request_id=request_id)
    assert route.registration_status(payload, response, db, ctx) == {
        "status": "completed", "account_reference": "TEST"}
    assert "no-store" in response.headers["Cache-Control"]


def test_pending_and_missing_never_write(registration):
    submit, create, _, ctx, db, _ = registration
    payload = route.RegistrationStatusRequest(registration_request_id=uuid4())
    db.scalar.return_value = False
    with pytest.raises(HTTPException) as error:
        submit(registration=json.dumps({**BASE, "registration_request_id": str(payload.registration_request_id)}), bank_statement=pdf())
    assert error.value.status_code == 409
    assert route.registration_status(payload, route.Response(), db, ctx) == {"status": "pending"}
    db.query.assert_not_called()
    db.scalar.return_value = True
    db.query.return_value.filter.return_value.first.return_value = None
    assert route.registration_status(payload, route.Response(), db, ctx) == {"status": "not_found"}
    filters = db.query.return_value.filter.call_args.args
    assert {item.left.key: item.right.value for item in filters} == {
        "company_id": ctx.company_id, "user_id": ctx.user.id, "status": "success",
        "action": route._REGISTRATION_ACTION, "request_id": str(payload.registration_request_id)}
    create.assert_not_called()
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_other_branch_receipt_denied(registration):
    _, _, _, ctx, db, _ = registration
    db.scalar.return_value = True
    db.query.return_value.filter.return_value.first.return_value = SimpleNamespace(branch_id=uuid4())
    with pytest.raises(HTTPException) as error:
        route.registration_status(route.RegistrationStatusRequest(registration_request_id=uuid4()),
                                  route.Response(), db, ctx)
    assert error.value.status_code == 403


def test_income_evidence_required_before_writes(registration):
    submit, create, _, ctx, db, storage = registration
    government = json.dumps(dict(BASE, employment_type="Government", cdas_employee_number="0000012"))
    for action in [lambda: submit(payslip=pdf()), lambda: submit(registration=government, bank_statement=pdf()),
                   lambda: route.open_company_client_account(route.CompanyClientRegistration(**BASE), db, ctx)]:
        with pytest.raises(HTTPException) as exc:
            action()
        assert exc.value.status_code == 422
    create.assert_not_called()
    storage.put.assert_not_called()
    db.commit.assert_not_called()


def test_existing_government_profile_cannot_bypass_evidence(registration):
    submit, _, account, _, db, storage = registration
    account.borrower = SimpleNamespace(employment_status="employed", employment_type="government")
    with pytest.raises(HTTPException) as exc:
        submit(registration=json.dumps(dict(BASE, registration_intent="link")), bank_statement=pdf())
    assert exc.value.status_code == 422
    db.rollback.assert_called_once()
    storage.put.assert_not_called()


def test_budget_uses_company_policy_and_preserves_minimum(registration, monkeypatch):
    _, _, _, ctx, db, _ = registration
    from services import quick_loan_affordability_service as engine
    monkeypatch.setattr(engine, "workload_routing_mode", lambda *args: "off")
    policy = SimpleNamespace(id=uuid4(), version=1, dependant_allowance=100, living_expense_buffer=100,
                             disposable_income_usage_percent=80, max_dti_percent=50, max_installment_income_percent=40,
                             min_verified_net_income=500, min_disposable_after_installment=900)
    db.query.return_value.filter.return_value.first.return_value = policy
    budget = route.RegistrationBudget(net=3000, living=1000, debt=500, dependants=2)
    response = route.Response()
    result = route.registration_budget(budget, response, db, ctx)
    assert float(result["estimate"]) == 300
    assert result["limiting_factors"] == ["minimum_remaining"]
    assert result["payroll_debt"] == "0.00"
    assert float(result["disposable"]) == 1200
    assert "no-store" in response.headers["Cache-Control"]
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_reader_retains_leading_zeros_and_checks_totals(monkeypatch):
    from services import registration_payslip as slip
    assert slip.fields("Staff No. : 0012345\nEmployee Reference : 00012345\nPay Period : DEC-2026") == {
        "staff": "0012345", "reference": "00012345", "period": "DEC-2026"}
    monkeypatch.setattr(slip, "_bands", lambda *args: [500, 530])
    amounts = iter([5000, 3000, 2001, 5000, 3000, 2000])
    monkeypatch.setattr(slip, "_amount", lambda *args: next(amounts))
    assert not slip.totals(SimpleNamespace(height=1000))
    assert slip.totals(SimpleNamespace(height=1000))["net"] == "3000"


def test_government_slip_batch_is_never_saved(registration, monkeypatch):
    from routers import cdas_api
    from services import registration_payroll
    monkeypatch.setattr(cdas_api, "_company_cdas_environment", lambda *_: "test")
    monkeypatch.setattr(registration_payroll, "require_proof", lambda *_: None)
    from services import registration_payslip as slip
    submit, _, _, _, db, storage = registration
    monkeypatch.setattr(slip, "_run", lambda *args: b"Pages: 8\n")
    details = json.dumps(dict(BASE, employment_type="government", cdas_employee_number="0000012"))
    with pytest.raises(HTTPException) as exc:
        submit(registration=details, payslip=pdf(), bank_statement=pdf())
    assert exc.value.status_code == 422
    db.rollback.assert_called_once()
    storage.put.assert_not_called()
    monkeypatch.setattr(slip, "_run", lambda *args: b"Pages: 1\n")
    submit(registration=details, payslip=pdf(), bank_statement=pdf())
    assert storage.put.call_count == 2
    db.commit.assert_called_once()


def test_payslip_preview_never_stores_data(registration, monkeypatch):
    from services import registration_payslip as slip
    _, create, _, ctx, db, storage = registration
    monkeypatch.setattr(slip, "preview", lambda raw: {"staff": "0000001"})
    response = route.Response()
    assert route.registration_payslip_preview(response, pdf(), ctx) == {"staff": "0000001"}
    assert "no-store" in response.headers["Cache-Control"]
    storage.put.assert_not_called()
    db.add.assert_not_called()
    create.assert_not_called()


@pytest.mark.parametrize("code", ["23503", "23505", "40001", "40P01"])
def test_rejected_commit_discards_only_staged_uploads(registration, code):
    from sqlalchemy.exc import DBAPIError
    submit, _, _, _, db, storage = registration
    cause = RuntimeError("commit rejected")
    cause.pgcode = code
    db.commit.side_effect = DBAPIError("COMMIT", {}, cause)
    with pytest.raises(DBAPIError):
        submit(identity=pdf(), payslip=pdf(), bank_statement=pdf())
    db.rollback.assert_called_once()
    assert storage.put.call_count == 3
    assert [c.args[0] for c in storage.delete.call_args_list] == [c.args[0] for c in storage.put.call_args_list]


@pytest.mark.parametrize("code,disconnected", [("40003", False), ("08006", True), (None, False), ("23503", True)])
def test_uncertain_commit_never_deletes_evidence(registration, code, disconnected):
    from sqlalchemy.exc import DBAPIError
    submit, _, _, _, db, storage = registration
    cause = RuntimeError("commit outcome uncertain")
    cause.sqlstate = code
    db.commit.side_effect = DBAPIError("COMMIT", {}, cause, connection_invalidated=disconnected)
    with pytest.raises(DBAPIError):
        submit(bank_statement=pdf())
    storage.put.assert_called_once()
    storage.delete.assert_not_called()


@pytest.mark.parametrize("extra, outcome", [
    ({}, "match"), ({"Name": "  SAMPLE ", "Surname": "borrower", "NID": "012345678900"}, "match"),
    ({"DOB": " 1990-01-01 "}, "match"), ({"DOB": "1990-01-02"}, "dob_mismatch"),
    ({"DOB": "1990-01-01T00:00:00+02:00"}, "match"),
    ({"DOB": "1990/1/1"}, "match"), ({"DOB": "01-01-1990"}, "match"),
    ({"DOB": "13/01/1990"}, "dob_mismatch"), ({"DOB": "01/13/1990"}, "dob_mismatch"),
    ({"DOB": None}, "unverified"), ({"DOB": ""}, "unverified"),
    ({"DOB": "01/02/1990"}, "unverified"), ({"DOB": "1990-02-29"}, "unverified"),
    ({"DOB": "2990-01-01"}, "unverified"), ({}, "missing_scan_dob"), ({}, "edit_dob"),
    ({"Name": "Sam"}, "mismatch"), ({"Surname": "Other"}, "mismatch"),
    ({"Name": "Borrower", "Surname": "Sample"}, "mismatch"),
    ({"Name": None}, "unverified"), ({"Surname": ""}, "unverified"),
    ({"Name": "S"}, "unverified"), ({"Name": "Sample Another"}, "unverified"),
    ({"EmployeeNo": "0000003"}, "employee"), ({}, "scan"), ({}, "slip"), ({}, "edit"),
])
def test_payroll_identity(registration, monkeypatch, extra, outcome):
    from unittest.mock import AsyncMock
    from integrations.cdas import CdasClient
    from routers import cdas_api as cdas
    from services import registration_payroll as payroll

    submit, create, _, ctx, db, storage = registration
    client = object.__new__(CdasClient)
    employee, nid = "0000001", "012345678901"
    post = AsyncMock(return_value={"EmployeeNo": employee, "Name": "Sample", "Surname": "Borrower", "DOB": BASE["date_of_birth"], **extra})
    monkeypatch.setattr(client, "_post_authenticated", post)
    record = MagicMock()
    monkeypatch.setattr(cdas, "_company_cdas_environment", lambda *_: "test")
    monkeypatch.setattr(cdas, "_prepare_cdas_business_operation", lambda *a, **kw: "test")
    monkeypatch.setattr(cdas, "_record_cdas_business_operation", record)
    monkeypatch.setattr(cdas, "get_company_cdas_client", lambda *a, **kw: client)
    monkeypatch.setattr(payroll, "_scan_content", lambda data: "clean")
    monkeypatch.setattr(payroll.registration_id_scan, "scan",
                        lambda raw: {"first_name": "Sample", "last_name": "Borrower",
                                     "date_of_birth": None if outcome == "missing_scan_dob" else BASE["date_of_birth"],
                                     "national_id": "012345678900" if outcome == "scan" else nid})
    monkeypatch.setattr(payroll.registration_payslip, "preview",
                        lambda raw: {"staff": "0000003" if outcome == "slip" else employee,
                                     "gross": "4500", "deductions": "1500", "net": "3000"})
    monkeypatch.setattr(payroll.registration_payslip, "single_page", lambda raw: True)

    def verify():
        return asyncio.run(route.registration_payroll_check(route.Response(), "Other" if outcome == "edit" else "Sample",
                                                            "Borrower", "1990-01-02" if outcome == "edit_dob" else BASE["date_of_birth"],
                                                            nid, employee,
                                                            pdf(), pdf(), None, db, ctx))

    if outcome != "match":
        with pytest.raises(HTTPException) as error:
            verify()
        assert error.value.status_code == 422
        assert ("PAYSLIP_NAME_MISMATCH" in str(error.value.detail)) == (outcome == "mismatch")
        assert ("PAYSLIP_DOB_MISMATCH" in str(error.value.detail)) == (outcome == "dob_mismatch")
        assert BASE["date_of_birth"] not in str(error.value.detail)
        assert nid not in str(error.value.detail)
        assert post.await_count == record.call_count == int(outcome not in ("scan", "slip", "edit", "missing_scan_dob", "edit_dob"))
        create.assert_not_called()
        storage.put.assert_not_called()
        return

    result = verify()
    assert BASE["date_of_birth"] not in str(result)
    assert nid not in str(result)
    assert result["income"]["receipt"] == result["proof"]
    assert result["income"]["net"] == "3000.00"
    assert payroll.checked_income(ctx, "test", route.PayslipIncome(**result["income"])) == (3000, 1500)
    record.assert_called_once()
    assert "NID" not in asyncio.run(client.get_employee_details(employee))
    details = dict(BASE, employment_type="government", national_id=nid,
                   cdas_employee_number=employee, payroll_proof=result["proof"])
    changed = b"%PDF-1.4\nother\n%%EOF"
    for fields, files in [
        ({"date_of_birth": "1990-01-02"}, {}), ({"first_name": "Other"}, {}), ({"middle_name": "Another"}, {}), ({"last_name": "Different"}, {}),
        ({"payroll_proof": None}, {}), ({"national_id": "012345678900"}, {}),
        ({"cdas_employee_number": "0000002"}, {}), ({"branch_id": str(uuid4())}, {}),
        ({}, {"identity": None}), ({}, {"identity": pdf(changed)}), ({}, {"payslip": pdf(changed)}),
    ]:
        with pytest.raises(HTTPException) as error:
            submit(registration=json.dumps({**details, **fields}), bank_statement=pdf(),
                   **{"identity": pdf(), "payslip": pdf(), **files})
        assert error.value.status_code == 422
    create.assert_not_called()
    storage.put.assert_not_called()
    submit(registration=json.dumps(details), identity=pdf(), payslip=pdf(), bank_statement=pdf())
    assert storage.put.call_count == 3
    db.commit.assert_called_once()
    monkeypatch.setattr(payroll.time, "time", lambda: result["expires_at"])
    with pytest.raises(HTTPException):
        submit(registration=json.dumps(details), identity=pdf(), payslip=pdf(), bank_statement=pdf())
    create.assert_called_once()


@pytest.mark.parametrize("change", ["company", "user", "environment", "missing"])
def test_other_verifications_cannot_authorize_link(registration, monkeypatch, change):
    from routers import cdas_api as cdas
    from services import registration_payroll as payroll

    submit, _, account, ctx, db, storage = registration
    account.borrower = SimpleNamespace(employment_status="employed", employment_type="government")
    monkeypatch.setattr(cdas, "_company_cdas_environment", lambda *_: "test")
    monkeypatch.setattr(payroll.registration_payslip, "single_page", lambda raw: True)
    receipt = payroll.proof(ctx, None, "other" if change == "environment" else "test",
                            BASE["national_id"], "0000001", pdf(), pdf(), int(payroll.time.time()) + 60, payroll.names("Sample", "Borrower"),
                            BASE["date_of_birth"])
    if change == "company":
        ctx.company_id = uuid4()
    elif change == "user":
        ctx.user.id = uuid4()
    elif change == "missing":
        receipt = None
    details = dict(BASE, registration_intent="link", cdas_employee_number="0000001", payroll_proof=receipt)
    with pytest.raises(HTTPException) as error:
        submit(registration=json.dumps(details), identity=pdf(), payslip=pdf(), bank_statement=pdf())
    assert "Verify this payslip" in str(error.value.detail)
    db.rollback.assert_called_once()
    storage.put.assert_not_called()
    db.commit.assert_not_called()


def test_payroll_names_preserve_order_and_normalize_typography():
    from services.registration_payroll import names
    assert names(" Sample   Extra ", "Ma’Test") == names("SAMPLE EXTRA", "Ma'Test")
    assert names("Extra Sample", "Ma'Test") != names("Sample Extra", "Ma'Test")


def test_payroll_birth_date_multipart_and_rejection(registration, monkeypatch):
    from unittest.mock import AsyncMock
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routers import cdas_api as cdas
    from services import registration_payroll as payroll

    _, create, _, ctx, db, storage = registration
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[route.get_db] = lambda: db
    app.dependency_overrides[route.get_tenant_context] = lambda: ctx
    dob = "1992-02-29"
    employee = {"Name": "Sample", "Surname": "Borrower", "EmployeeNo": "0000001"}
    provider = SimpleNamespace(get_employee_details=AsyncMock(return_value=employee))
    monkeypatch.setattr(cdas, "_prepare_cdas_business_operation", lambda *a, **kw: "test")
    monkeypatch.setattr(cdas, "_record_cdas_business_operation", MagicMock())
    monkeypatch.setattr(cdas, "get_company_cdas_client", lambda *a, **kw: provider)
    monkeypatch.setattr(payroll, "_scan_content", lambda data: "clean")
    monkeypatch.setattr(payroll.registration_id_scan, "scan", lambda raw: {**BASE, "date_of_birth": dob})
    monkeypatch.setattr(payroll.registration_payslip, "preview", lambda raw: {
        "staff": employee["EmployeeNo"], "gross": "4500.00", "deductions": "1500.00", "net": "3000.00",
    })
    from services import quick_loan_affordability_service as engine
    monkeypatch.setattr(engine, "workload_routing_mode", lambda *args: "off")
    monkeypatch.setattr(cdas, "_company_cdas_environment", lambda *_: "test")
    db.query.return_value.filter.return_value.first.return_value = SimpleNamespace(
        id=uuid4(), version=1, dependant_allowance=100, living_expense_buffer=100,
        disposable_income_usage_percent=80, max_dti_percent=50, max_installment_income_percent=40,
        min_verified_net_income=500, min_disposable_after_installment=900,
    )
    endpoint = "/company-clients/registration-payroll-check"
    fields = dict(national_id=BASE["national_id"], employee_no=employee["EmployeeNo"],
                  given_names="Sample", surname="Borrower")
    files = {key: ("synthetic.pdf", b"%PDF-1.4\n%%EOF", "application/pdf") for key in ("identity", "payslip")}
    with TestClient(app) as client:
        for dates in ({}, {"date_of_birth": [dob, dob]}, {"date_of_birth": "1992-03-01"}):
            response = client.post(endpoint, data={**fields, **dates}, files=files)
            assert response.status_code == 422
            assert dob not in response.text
        provider.get_employee_details.assert_not_awaited()
        fields["date_of_birth"] = dob
        missing = client.post(endpoint, data=fields, files=files)
        assert missing.status_code == 422 and "not verified" in missing.text
        employee["DOB"] = "1992-02-28"
        rejected = client.post(endpoint, data=fields, files=files)
        assert rejected.status_code == 422
        assert rejected.json()["detail"]["code"] == "PAYSLIP_DOB_MISMATCH"
        assert employee["DOB"] not in rejected.text
        employee["DOB"] = dob
        verified = client.post(endpoint, data=fields, files=files)
        assert verified.status_code == 200 and verified.json()["proof"]
        assert "no-store" in verified.headers["cache-control"]
        assert all(dob not in r.text for r in (missing, rejected, verified))
        budget = dict(payroll=verified.json()["income"], living="500", dependants="2", tracked="600.00",
                      loanhub="300", debt="100", payroll_debt="400")
        calculated = client.post("/company-clients/registration-budget", json=budget)
        assert calculated.status_code == 200 and calculated.json()["estimate"] == "500.00"
        assert calculated.json()["limiting_factors"] == ["debt_ratio"]
        assert calculated.json()["payroll_debt"] == "400.00"
        assert "no-store" in calculated.headers["cache-control"]
        assert verified.json()["proof"] not in calculated.text
        budget["payroll"].update(gross="5500.00", net="4000.00")
        altered = client.post("/company-clients/registration-budget", json=budget)
        assert altered.status_code == 422 and "4000" not in altered.text
    assert provider.get_employee_details.await_count == 3
    create.assert_not_called()
    storage.put.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize("raw", [
    "29/02/1992", "2-29-1992", "1992/2/29", "1992-02-29T00:00:00.0000000+02:00",
    "1992-02-29 23:59:59-04:00", "1992-02-29T00:00Z",
])
def test_cdas_calendar_day_is_preserved(raw):
    from services.registration_payroll import birth_date

    assert birth_date(raw, "CDAS") == "1992-02-29"
    for source in ("Scanned ID", "Registration"):
        with pytest.raises(HTTPException):
            birth_date(raw, source)


@pytest.mark.parametrize("raw", [
    "03/04/1990", "4-3-1990", "29-02-1991", "1990/02-10", "1990-01-01T25:00",
    "1990-01-01T00:00+02:60", "1990-01-01 extra", "01/01/90", "0001-01-01",
    "19900101", 19900101, False, "0/0/1990", "1990-00-00",
])
def test_uncertain_cdas_dates_never_become_mismatches(raw):
    from services.registration_payroll import check_employee

    record = dict(EmployeeNo="0000001", Name="Sample", Surname="Borrower", DOB=raw)
    with pytest.raises(HTTPException) as error:
        check_employee(record, "0000001", ("sample", "borrower"), "1990-04-03")
    assert error.value.status_code == 422
    assert "not verified" in error.value.detail
    assert str(raw) not in error.value.detail


@pytest.mark.parametrize("slip", [
    {}, {"gross": "4000", "net": "3000"}, {"gross": "4000", "deductions": "1000", "net": "3001"},
    {"gross": "4000", "deductions": "-1", "net": "4001"},
    {"gross": "4000", "deductions": "NaN", "net": "3000"},
])
def test_unreconciled_pay_is_not_issued(slip):
    from services.registration_payroll import reconciled_totals
    assert reconciled_totals(slip) is None


def test_matched_budget_is_read_only_and_counts_payroll_loans_once(registration, monkeypatch):
    from routers import cdas_api
    from services import registration_payroll as payroll, quick_loan_affordability_service as engine

    _, create, _, ctx, db, storage = registration
    monkeypatch.setattr(engine, "workload_routing_mode", lambda *args: "off")
    monkeypatch.setattr(cdas_api, "_company_cdas_environment", lambda *_: "test")
    policy = SimpleNamespace(id=uuid4(), version=1, dependant_allowance=100, living_expense_buffer=100,
                             disposable_income_usage_percent=80, max_dti_percent=50, max_installment_income_percent=40,
                             min_verified_net_income=500, min_disposable_after_installment=900)
    db.query.return_value.filter.return_value.first.return_value = policy
    totals = payroll.reconciled_totals(dict(gross="4500", deductions="1500", net="3000"))
    expiry = int(payroll.time.time()) + 900
    receipt = payroll.proof(ctx, None, "test", BASE["national_id"], "0000001", pdf(), pdf(), expiry,
                            payroll.names("Sample", "Borrower"), BASE["date_of_birth"])
    evidence = {**totals, "receipt": receipt, "signature": payroll.sign_income(ctx, "test", receipt, totals)}

    def calculate(**kw):
        params = dict(payroll=evidence, tracked=600, loanhub=300, debt=100, payroll_debt=400,
                      living=500, dependants=2)
        return route.registration_budget(route.RegistrationBudget(**{**params, **kw}), route.Response(), db, ctx)

    assert calculate() == dict(source="matched_payslip", disposable="1600.00", estimate="500.00",
                               allowances="300.00", monthly_commitments="1000.00", outside_payroll="600.00",
                               minimum_remaining="900.00", remaining="1100.00",
                               limiting_factors=["debt_ratio"], payroll_debt="400.00")
    assert calculate(payroll_debt=0)["estimate"] == "300.00"
    assert calculate(tracked=1400)["estimate"] == "0.00"
    assert calculate(living=3000)["estimate"] == "0.00"
    assert calculate(living=700)["limiting_factors"] == ["debt_ratio", "minimum_remaining"]
    assert calculate(living=3000)["limiting_factors"] == ["minimum_remaining", "disposable_share"]
    assert calculate(tracked=1400)["limiting_factors"] == ["debt_ratio", "minimum_remaining"]
    policy.disposable_income_usage_percent = 20
    assert calculate()["limiting_factors"] == ["disposable_share"]
    policy.max_installment_income_percent = 10
    assert calculate()["limiting_factors"] == ["instalment_share"]
    policy.min_verified_net_income = 3001
    assert calculate()["limiting_factors"] == ["minimum_income"]
    assert calculate()["estimate"] == "0.00"
    for changes in [dict(net=9000), dict(payroll_debt=1001), dict(tracked=2000, payroll_debt=1501),
                    dict(payroll={**evidence, "gross": "4700", "net": "3200"}),
                    dict(payroll={**evidence, "signature": "0" * 64}), dict(payroll=None)]:
        with pytest.raises(HTTPException) as exc:
            calculate(**changes)
        assert exc.value.status_code == 422
    with pytest.raises(HTTPException):
        payroll.checked_income(ctx, "other", route.PayslipIncome(**evidence))
    with pytest.raises(HTTPException):
        payroll.checked_income(SimpleNamespace(company_id=uuid4(), user=ctx.user), "test", route.PayslipIncome(**evidence))
    monkeypatch.setattr(payroll.time, "time", lambda: expiry)
    with pytest.raises(HTTPException):
        calculate()
    db.add.assert_not_called()
    db.commit.assert_not_called()
    create.assert_not_called()
    storage.put.assert_not_called()
