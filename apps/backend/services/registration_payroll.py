"""Short-lived, private verification of the exact registration evidence."""
import hashlib
import hmac
import json
import re
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from fastapi import HTTPException

from database.config.config import settings
from services import registration_id_scan, registration_payslip
from services.file_service import _scan_content, _validate_content


def valid_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9]{12}", value)) and value != "0" * 12


def _name(value):
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFC", value).casefold()
    text = text.translate(str.maketrans("’‘ʼ‐‑", "'''--"))
    text = " ".join(text.split())
    if not re.fullmatch(r"[^\W\d_]+(?:[ '-][^\W\d_]+)*", text):
        return ""
    if any(sum(c.isalpha() for c in part) < 2 for part in text.split()):
        return ""
    return text


def names(given, surname):
    result = _name(given), _name(surname)
    if not all(result):
        raise HTTPException(422, "Full given names and surname needed. Check the ID and payroll details.")
    return result


def _cdas_calendar_date(text):
    # A birthday is a calendar date. Keep the written day even with a UTC offset.
    if re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}"
        r"(?::[0-9]{2}(?:\.[0-9]{1,9})?)?(?:Z|[+-](?:0[0-9]|1[0-3]):[0-5][0-9]|[+-]14:00)?",
        text,
    ):
        return datetime.fromisoformat(text).date()
    year_first = re.fullmatch(r"([0-9]{4})([-/])([0-9]{1,2})\2([0-9]{1,2})", text)
    if year_first:
        return date(*(int(value) for value in year_first.group(1, 3, 4)))
    year_last = re.fullmatch(r"([0-9]{1,2})([-/])([0-9]{1,2})\2([0-9]{4})", text)
    if year_last:
        first, second, year = map(int, year_last.group(1, 3, 4))
        # Never use the applicant's date to choose between two interpretations.
        if first > 12 or first == second:
            return date(year, second, first)
        if second > 12:
            return date(year, first, second)
    raise ValueError("Unrecognized or ambiguous CDAS date")


def birth_date(value, source):
    text = value.strip() if isinstance(value, str) else ""
    try:
        if source == "CDAS":
            parsed = _cdas_calendar_date(text)
        elif re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
            parsed = date.fromisoformat(text)
        else:
            raise ValueError
        if date(1900, 1, 1) <= parsed < datetime.now(timezone(timedelta(hours=2))).date():
            return parsed.isoformat()
    except ValueError:
        pass
    raise HTTPException(422, f"{source} date of birth missing, invalid or ambiguous. Payslip not verified.")


def inspect_documents(identity, payslip, national_id, employee_no):
    if not valid_id(national_id) or not re.fullmatch(r"[0-9]{1,100}", employee_no):
        raise HTTPException(422, "Check the national ID and payroll number.")
    if not registration_id_scan.slots.acquire(blocking=False):
        raise HTTPException(429, "Document reader busy. Try again shortly.")
    try:
        documents = []
        for upload in (identity, payslip):
            try:
                raw = upload.file.read(25 * 1024 * 1024 + 1)
            finally:
                upload.file.seek(0)
            if len(raw) > 25 * 1024 * 1024:
                raise HTTPException(413, "File too large.")
            mime, _ = _validate_content(raw, original_name=upload.filename or "",
                                        declared_mime=upload.content_type or "")
            if mime not in {"application/pdf", "image/png", "image/jpeg"}:
                raise HTTPException(415, "Choose a PDF, JPG or PNG.")
            _scan_content(raw)
            documents.append(raw)
        try:
            scanned = registration_id_scan.scan(documents[0]) or {}
        except Exception:
            scanned = {}
        if scanned.get("national_id") != national_id:
            raise HTTPException(422, "The national ID scan could not confirm the entered ID. Scan again.")
        try:
            slip = registration_payslip.preview(documents[1])
        except Exception:
            raise HTTPException(422, "Cannot read this payslip. Attach one clear payslip page.") from None
        if employee_no not in (slip.get("staff"), slip.get("reference")):
            raise HTTPException(422, "The employee number was not found on this payslip. Check the original.")
        return (names(scanned.get("first_name"), scanned.get("last_name")),
                birth_date(scanned.get("date_of_birth"), "Scanned ID"), reconciled_totals(slip))
    finally:
        registration_id_scan.slots.release()


def check_employee(employee, employee_no, scanned_names, scanned_dob):
    if str(employee.get("EmployeeNo") or "").strip() != employee_no:
        raise HTTPException(422, "CDAS returned a different employee number. Verification failed.")
    if birth_date(employee.get("DOB"), "CDAS") != scanned_dob:
        raise HTTPException(422, {"code": "PAYSLIP_DOB_MISMATCH",
                                  "message": "Payslip rejected. The CDAS date of birth differs from the scanned ID."})
    payroll_names = names(employee.get("Name"), employee.get("Surname"))
    if payroll_names != scanned_names:
        if payroll_names[1] == scanned_names[1] and payroll_names[0].split()[0] == scanned_names[0].split()[0]:
            raise HTTPException(422, "Given names differ. Check any middle names before verifying the payslip.")
        raise HTTPException(422, {"code": "PAYSLIP_NAME_MISMATCH",
                                  "message": "Payslip rejected. CDAS names differ from the scanned ID."})


def _digest(upload):
    digest = hashlib.sha256()
    upload.file.seek(0)
    try:
        while chunk := upload.file.read(256 * 1024):
            digest.update(chunk)
    finally:
        upload.file.seek(0)
    return digest.hexdigest()


def proof(context, branch, environment, national_id, employee_no, identity, payslip, expiry, verified_names, verified_dob):
    # The receipt exposes only its expiry and a MAC, never a payroll or national ID.
    body = json.dumps(["registration-payroll-dob-v3", verified_names, verified_dob, str(context.company_id), str(context.user.id),
                       str(branch or context.branch_id), environment, national_id, employee_no,
                       _digest(identity), _digest(payslip), expiry], separators=(",", ":")).encode()
    return f"{expiry}." + hmac.digest(settings.SECRET_KEY.encode(), body, "sha256").hex()


def require_proof(context, environment, payload, identity_type, identity, payslip):
    value = payload.payroll_proof or ""
    if identity_type == "national_id" and identity and payslip and re.fullmatch(r"[0-9]{10}\.[a-f0-9]{64}", value):
        expiry = int(value.split(".")[0])
        if expiry > time.time() and hmac.compare_digest(value, proof(
            context, payload.branch_id, environment, (payload.national_id or "").strip(),
            (payload.cdas_employee_number or "").strip(), identity, payslip, expiry,
            names(f"{payload.first_name} {payload.middle_name or ''}", payload.last_name),
            payload.date_of_birth.isoformat(),
        )):
            return
    raise HTTPException(422, "Verify this payslip against the names and date of birth on the scanned ID with CDAS in Step 3.")


def reconciled_totals(slip):
    """Only use complete, balanced totals from the same single-page OCR pass."""
    values = [str(slip.get(key, "")) for key in ("gross", "deductions", "net")]
    if any(not re.fullmatch(r"[0-9]{1,12}(?:[.][0-9]{1,2})?", value) for value in values):
        return None
    gross, deductions, net = map(Decimal, values)
    if gross <= 0 or gross != deductions + net:
        return None
    return {"gross": f"{gross:.2f}", "deductions": f"{deductions:.2f}", "net": f"{net:.2f}"}


def sign_income(context, environment, receipt, totals):
    # The registration receipt already binds the borrower, branch and both files.
    data = json.dumps(["registration-income-v1", str(context.company_id), str(context.user.id),
                       environment, receipt, totals["gross"], totals["deductions"], totals["net"]]).encode()
    return hmac.digest(settings.SECRET_KEY.encode(), data, "sha256").hex()


def checked_income(context, environment, evidence):
    totals = reconciled_totals(evidence.model_dump())
    if (totals and int(evidence.receipt.split(".")[0]) > time.time()
            and hmac.compare_digest(evidence.signature, sign_income(context, environment, evidence.receipt, totals))):
        return Decimal(totals["net"]), Decimal(totals["deductions"])
    raise HTTPException(422, "Verify the current payslip again before estimating affordability.")
