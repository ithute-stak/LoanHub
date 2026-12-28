"""Short-lived, private verification of the exact registration evidence."""
import hashlib
import hmac
import json
import re
import time

from fastapi import HTTPException

from database.config.config import settings
from services import registration_id_scan, registration_payslip
from services.file_service import _scan_content, _validate_content


def valid_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9]{12}", value)) and value != "0" * 12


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
            scanned = (registration_id_scan.scan(documents[0]) or {}).get("national_id")
        except Exception:
            scanned = None
        if not valid_id(scanned) or scanned != national_id:
            raise HTTPException(422, "The national ID scan could not confirm the entered ID. Scan again.")
        try:
            slip = registration_payslip.preview(documents[1])
        except Exception:
            raise HTTPException(422, "Cannot read this payslip. Attach one clear payslip page.") from None
        if employee_no not in (slip.get("staff"), slip.get("reference")):
            raise HTTPException(422, "The employee number was not found on this payslip. Check the original.")
    finally:
        registration_id_scan.slots.release()


def check_employee(employee, employee_no, national_id):
    if str(employee.get("EmployeeNo") or "").strip() != employee_no:
        raise HTTPException(422, "CDAS returned a different employee number. Verification failed.")
    nid = employee.get("NID")
    if not valid_id(nid) or not valid_id(national_id):
        raise HTTPException(422, "CDAS national ID unavailable or invalid. Payslip not verified.")
    if nid != national_id:
        raise HTTPException(422, {"code": "PAYSLIP_ID_MISMATCH",
                                  "message": "Payslip rejected. The CDAS national ID differs from the scanned ID."})


def _digest(upload):
    digest = hashlib.sha256()
    upload.file.seek(0)
    try:
        while chunk := upload.file.read(256 * 1024):
            digest.update(chunk)
    finally:
        upload.file.seek(0)
    return digest.hexdigest()


def proof(context, branch, environment, national_id, employee_no, identity, payslip, expiry):
    # The receipt exposes only its expiry and a MAC, never a payroll or national ID.
    body = json.dumps(["registration-payroll-v1", str(context.company_id), str(context.user.id),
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
        )):
            return
    raise HTTPException(422, "Verify this payslip against the scanned national ID with CDAS in Step 3.")
