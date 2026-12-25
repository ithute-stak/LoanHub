from io import BytesIO
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response, UploadFile
from starlette.datastructures import Headers

from database.models.enums import UserRole
from routers.company_clients import registration_id_scan
from services import file_service, registration_id_scan as reader


SAMPLE = """Kingdom of Lesotho
National Identity Card
ID Number
123456789012
Surname
MOCK
First Name
ALPHA
Nationality
Mosotho
Date of Birth
05/11/1990 Sex Female
Place of Issue
Maseru
Date of Expiry
05/11/2030"""


def test_fields_require_two_matching_reads():
    assert reader.fields(SAMPLE, "123456789012") == {
        "national_id": "123456789012", "first_name": "ALPHA", "last_name": "MOCK",
        "gender": "female", "date_of_birth": "1990-11-05", "nationality": "Mosotho",
    }
    assert not reader.fields(SAMPLE, "123456789013")
    assert not reader.fields("ID Number 123456789012", "123456789012")
    assert "date_of_birth" not in reader.fields(SAMPLE.replace("05/11", "31/02"), "123456789012")


def submit(role=UserRole.LOAN_OFFICER, data=b"%PDF-1.4\n%%EOF"):
    context = NS(company_id=uuid4(), is_platform_admin=False, staff=NS(role=role))
    upload = UploadFile(BytesIO(data), filename="qa.pdf", headers=Headers({"content-type": "application/pdf"}))
    response = Response()
    return registration_id_scan(response, upload, context), response


def test_preview_private_and_scanned(monkeypatch):
    calls = []
    monkeypatch.setattr(file_service, "_scan_content", lambda data: calls.append("scan"))
    monkeypatch.setattr(reader, "scan", lambda data: calls.append("ocr") or {"national_id": "123456789012"})
    result, response = submit()
    assert result == {"national_id": "123456789012"}
    assert calls == ["scan", "ocr"]
    assert "no-store" in response.headers["Cache-Control"]


def test_rejects_non_lending_staff_and_large_files():
    with pytest.raises(HTTPException) as error:
        submit(UserRole.AUDITOR)
    assert error.value.status_code == 403
    with pytest.raises(HTTPException) as error:
        submit(data=b"x" * (10 * 1024 * 1024 + 1))
    assert error.value.status_code == 413


def test_unreadable_scan_never_echoes_identity(monkeypatch):
    monkeypatch.setattr(file_service, "_scan_content", lambda data: None)
    def fail(data):
        raise ValueError("SENSITIVE")
    monkeypatch.setattr(reader, "scan", fail)
    with pytest.raises(HTTPException) as error:
        submit()
    assert error.value.status_code == 422
    assert "SENSITIVE" not in error.value.detail


def test_date_with_sex_label_between_birth_label_and_date():
    text = SAMPLE.replace("05/11/1990 Sex Female", "Sex Female 05/11/1990")
    assert reader.fields(text, "123456789012")["date_of_birth"] == "1990-11-05"
