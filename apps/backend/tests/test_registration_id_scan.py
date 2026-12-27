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


def _scan_pdf(extra=b""):
    from PIL import Image
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=400)
    jpeg = BytesIO()
    Image.new("RGB", (300, 400), "white").save(jpeg, "JPEG")
    obj = DecodedStreamObject()
    obj.set_data(jpeg.getvalue())
    for key, value in {"Type": "/XObject", "Subtype": "/Image", "ColorSpace": "/DeviceRGB",
                       "BitsPerComponent": 8, "Width": 300, "Height": 400, "Filter": "/DCTDecode"}.items():
        obj[NameObject("/" + key)] = NameObject(value) if isinstance(value, str) else NumberObject(value)
    page["/Resources"][NameObject("/XObject")] = DictionaryObject({NameObject("/Im"): writer._add_object(obj)})
    stream = DecodedStreamObject()
    stream.set_data(b"q 300 0 0 400 0 0 cm /Im Do Q" + extra)
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_plain_scan_only_no_hidden_overlay(monkeypatch):
    assert reader._page_image(_scan_pdf()).size == (2700, 3600)
    assert reader._page_image(_scan_pdf(b" 0 0 300 400 re f")) is None
    monkeypatch.setattr(reader, "_render_scan", lambda data: {"fallback": True})
    monkeypatch.setattr(reader, "_fast_fields", lambda image: {"national_id": "123456789012"})
    assert reader.scan(_scan_pdf()) == {"fallback": True}
    assert reader.scan(b"%PDF-broken") == {"fallback": True}


def test_quick_preview_still_requires_independent_digits(monkeypatch):
    monkeypatch.setattr(reader, "_card", lambda image, **kwargs: reader.Image.new("L", (900, 600)))
    monkeypatch.setattr(reader, "_read", lambda image, digits=False: "123456789013" if digits else SAMPLE)
    assert reader._fast_fields(None) == {}
    monkeypatch.setattr(reader, "_read", lambda image, digits=False: "123456789012" if digits else SAMPLE)
    monkeypatch.setattr(reader, "_render_scan", lambda data: pytest.fail("unexpected second render"))
    assert reader.scan(_scan_pdf()) == reader.fields(SAMPLE, "123456789012")
