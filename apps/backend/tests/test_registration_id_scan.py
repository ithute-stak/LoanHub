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


@pytest.mark.parametrize("fmt", ["JPEG", "PNG"])
@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_image_preview_orients_before_reading(monkeypatch, fmt, angle):
    from PIL import Image, ImageDraw

    card = Image.new("L", (960, 600), 245)
    draw = ImageDraw.Draw(card)
    draw.rectangle((90, 360, 490, 460), fill=35)
    draw.rectangle((350, 50, 450, 110), fill=0)

    def read(image, digits=False):
        if digits:
            assert image.getpixel((100, 20)) > 200
            return "123456789012"
        assert image.getpixel((120, 75)) < 60
        return SAMPLE

    from contextlib import nullcontext
    monkeypatch.setattr(reader, "start_pair", lambda: nullcontext(read))
    # Keep a visible card border so the real mask includes the entire fixture.
    draw.rectangle((0, 0, 959, 599), outline=100, width=30)
    data = BytesIO()
    card.rotate(angle, expand=True).save(data, fmt)
    monkeypatch.setattr(reader, "_read", read)
    monkeypatch.setattr(reader, "_full_fields", lambda image: pytest.fail("unexpected fallback"))
    assert reader.scan(data.getvalue()) == reader.fields(SAMPLE, "123456789012")


def test_partial_image_preview_reuses_prepared_image(monkeypatch):
    from PIL import Image

    from contextlib import nullcontext
    monkeypatch.setattr(reader, "start_pair", lambda: nullcontext(None))
    image = Image.new("L", (960, 600))
    monkeypatch.setattr(reader, "_prepare", lambda *args: image)
    monkeypatch.setattr(reader, "_fast_fields", lambda *a, **kw: {"national_id": "123456789012"})
    monkeypatch.setattr(reader, "_full_fields", lambda gray: {"reused": gray is image})
    assert reader.scan(b"fixture") == {"reused": True}


def test_dim_paper_is_separated_from_card():
    from PIL import Image, ImageDraw

    page = Image.new("L", (1200, 1600), 165)
    ImageDraw.Draw(page).rectangle((120, 480, 1079, 1079), fill=90)
    page.putpixel((0, 0), 255)
    corrected = reader._normalize_light(page)
    card = reader._card(corrected, region_only=True)
    assert 940 <= card.width <= 1000 and 580 <= card.height <= 640
    assert reader._normalize_light(corrected) is corrected


def test_sharpen_only_soft_print():
    from PIL import Image, ImageDraw, ImageFilter

    card = Image.new("L", (960, 600), 225)
    draw = ImageDraw.Draw(card)
    for x in range(0, card.width, 32):
        draw.rectangle((x, 0, x + 15, 599), fill=30)
    assert reader._restore_edges(card) is card
    soft = card.filter(ImageFilter.GaussianBlur(1))
    restored = reader._restore_edges(soft)
    assert restored.getpixel((15, 300)) < soft.getpixel((15, 300))
    assert restored.getpixel((16, 300)) > soft.getpixel((16, 300))



@pytest.mark.parametrize("matches", [True, False])
def test_concurrent_text_blocks_require_matching_digits(monkeypatch, matches):
    text = reader.Image.new("L", (600, 400), 255)
    calls = []

    def read(image, digits=False):
        calls.append(image.height)
        if digits:
            return "123456789012" if matches else "123456789013"
        if image is text:
            return SAMPLE
        if image.height == 248:
            return SAMPLE.split("First Name")[0]
        return "First Name" + SAMPLE.split("First Name")[1]

    monkeypatch.setattr(reader, "_read", read)
    result = reader._read_regions(text, text.crop((0, 0, 100, 40)), split_rows=True)
    assert calls.count(40) == 1
    assert 248 in calls and 152 in calls
    if matches:
        assert 400 not in calls
        assert result == reader.fields(SAMPLE, "123456789012")
    else:
        assert result == {}


@pytest.mark.parametrize("ink", [False, True])
def test_no_text_cut_and_recovery_for_partial_blocks(monkeypatch, ink):
    text = reader.Image.new("L", (600, 400), 255)
    if ink:
        text.putpixel((100, 248), 0)
    calls = []

    def read(image, digits=False):
        if digits:
            return "123456789012"
        calls.append(image.height)
        return SAMPLE if image is text else ""

    monkeypatch.setattr(reader, "_read", read)
    result = reader._read_regions(text, text.crop((0, 0, 100, 40)), split_rows=True)
    assert result == reader.fields(SAMPLE, "123456789012")
    assert calls[-1] == 400
    assert len(calls) == (1 if ink else 3)


def test_shadow_peak_requires_light_paper():
    from services.id_photo import mask_thresholds

    page = reader.Image.new("L", (300, 400), 250)
    assert mask_thresholds(page) == (205, 235)
    page.paste(160, (20, 30, 260, 100))
    assert mask_thresholds(page)[0] < 160
    assert mask_thresholds(reader.Image.new("L", page.size, 160)) == (205, 235)


def test_detect_five_rows_or_decline_incomplete_layout():
    from services.id_photo import _bands

    image = reader.Image.new("L", (900, 600), 255)
    for y in range(180, 361, 45):
        image.paste(30, (290, y, 640, y+20))
    assert len(_bands(image)) == 5
    image.paste(255, (0, 180, 900, 201))
    assert _bands(image) is None


def test_oblique_text_angle_independent_of_border():
    from services.id_photo import _alignment

    image = reader.Image.new("L", (900, 600), 255)
    for y in range(180, 361, 45):
        image.paste(25, (290, y, 690, y+16))
    gain, angle = _alignment(image.rotate(4, fillcolor=255))
    assert gain > 1.15 and abs(angle + 4) <= 1


@pytest.mark.parametrize("shadow", [True, False])
def test_corrected_photo_requires_independent_digits(monkeypatch, shadow):
    image = reader.Image.new("L", (900, 600), 255)
    monkeypatch.setattr(reader, "_card", lambda *a, **kw: (image, shadow))
    monkeypatch.setattr(reader, "photo_regions", lambda *a, **kw: ("top", "bottom", "digits"))
    first, second = SAMPLE.split("First Name")

    def read(part, digits=False, *, dense=False):
        if digits:
            assert part == "digits"
            return "123456789013"
        if part == "bottom":
            assert dense == (not shadow)
            return "First Name" + second
        return first

    monkeypatch.setattr(reader, "_read", read)
    assert reader._fast_fields(image, orient=True) == {}


def test_pair_is_one_shot_with_distinct_modes(monkeypatch):
    from services import id_ocr
    from unittest.mock import MagicMock

    processes = []

    def start(args, **kwargs):
        process = MagicMock()
        process.__enter__.return_value = process
        process.returncode = 0
        process.communicate.return_value = (b"result", None)
        processes.append((args, process))
        return process

    monkeypatch.setattr(id_ocr.subprocess, "Popen", start)
    crop = reader.Image.new("L", (50, 20))
    for _ in range(2):
        with id_ocr.start_pair() as read:
            assert read(crop, True) == "result"
            assert read(crop) == "result"
    assert [args[4] for args, _ in processes] == ["7", "11", "7", "11"]
    for args, process in processes:
        process.communicate.assert_called_once()
        assert process.communicate.call_args.kwargs["timeout"] == 6
        process.__exit__.assert_called_once()


@pytest.mark.parametrize("failure", ["start", "crop", "timeout"])
def test_reap_readers_on_error(monkeypatch, failure):
    from services import id_ocr
    from unittest.mock import MagicMock
    import subprocess

    processes = []

    def start(*a, **kw):
        if processes and failure == "start":
            raise OSError
        process = MagicMock()
        process.__enter__.return_value = process
        process.poll.return_value = None
        process.communicate.side_effect = subprocess.TimeoutExpired("tesseract", 6)
        processes.append(process)
        return process

    monkeypatch.setattr(id_ocr.subprocess, "Popen", start)
    with pytest.raises((ValueError, OSError, subprocess.TimeoutExpired)):
        with id_ocr.start_pair() as read:
            if failure == "crop":
                raise ValueError
            read(reader.Image.new("L", (50, 20)))
    assert len(processes) == (1 if failure == "start" else 2)
    for process in processes:
        process.kill.assert_called_once()
        process.__exit__.assert_called_once()


def test_preview_timing_logs_only_durations(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routers import company_clients

    events = []
    app = FastAPI()
    app.include_router(company_clients.router)
    app.dependency_overrides[company_clients.get_tenant_context] = lambda: NS(
        company_id=uuid4(), is_platform_admin=False, role=UserRole.LOAN_OFFICER,
        staff=NS(role=UserRole.LOAN_OFFICER),
    )
    monkeypatch.setattr(company_clients.structlog, "get_logger",
                        lambda *a: NS(info=lambda name, **kw: events.append((name, kw))))
    monkeypatch.setattr(file_service, "_scan_content", lambda data: None)
    monkeypatch.setattr(reader, "scan", lambda data: {"national_id": "123456789012"})
    route = next(r.path for r in company_clients.router.routes if r.path.endswith("/registration-id-scan"))
    with TestClient(app) as client:
        response = client.post(route, files={"identity": ("sample.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")})
    assert response.status_code == 200
    assert events[0][0] == "id_preview_timing"
    assert set(events[0][1]) == {"context_ms", "validation_ms", "recognition_ms"}
    assert all(isinstance(v, float) and v >= 0 for v in events[0][1].values())

def test_preview_rejects_bad_or_oversized_compressed_data():
    import gzip
    from routers.company_clients import _unpack_preview

    packed = gzip.compress(b"jpeg")
    assert _unpack_preview(packed, 4) == b"jpeg"
    for bad in (packed[:-1], packed + packed, packed + b"junk", b"abc", gzip.compress(b"")):
        with pytest.raises(HTTPException) as err:
            _unpack_preview(bad, 4)
        assert err.value.status_code == 400
    with pytest.raises(HTTPException) as err:
        _unpack_preview(gzip.compress(b"X" * 50000), 512)
    assert err.value.status_code == 413


def test_compressed_scan_validates_and_scans_original_bytes(monkeypatch):
    import gzip
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routers import company_clients

    app = FastAPI()
    app.include_router(company_clients.router)
    app.dependency_overrides[company_clients.get_tenant_context] = lambda: NS(
        company_id=uuid4(), is_platform_admin=False, role=UserRole.LOAN_OFFICER,
        staff=NS(role=UserRole.LOAN_OFFICER),
    )
    original = b"\xff\xd8\xff" + b"x" * 9000
    seen = []
    def validate(raw, **kwargs):
        seen.append(("validate", raw))
        return "image/jpeg", "jpg"

    monkeypatch.setattr(file_service, "_validate_content", validate)
    monkeypatch.setattr(file_service, "_scan_content", lambda raw: seen.append(("security", raw)))
    monkeypatch.setattr(reader, "scan", lambda raw: seen.append(("ocr", raw)) or {"national_id": "123456789012"})
    route = next(r.path for r in company_clients.router.routes if r.path.endswith("/registration-id-scan"))
    files = {"identity": ("sample.jpg", gzip.compress(original), "image/jpeg")}
    with TestClient(app) as client:
        assert client.post(route, files=files, data={"preview_encoding": "bad"}).status_code == 415
        response = client.post(route, files=files, data={"preview_encoding": "gzip"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert seen == [(step, original) for step in ("validate", "security", "ocr")]
