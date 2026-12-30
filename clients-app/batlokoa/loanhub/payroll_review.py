"""Government payroll review bridge; synthetic-only until separately approved.

LoanHub's actual verification operation writes a CDAS business audit entry.
This draft can exercise the exact HTTP contract only with an explicitly
injected MockTransport. No default or environment-controlled release switch,
no operational verification, storage, borrower creation or financial command.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hmac
import json
import re
from threading import BoundedSemaphore
from time import time
from uuid import UUID

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse
from python_multipart import MultipartParser
from python_multipart.multipart import parse_options_header
from starlette.concurrency import run_in_threadpool

from backend.app.loanhub_staff_verifier import StaffVerificationTemporary
from backend.app.staff_authorization import StaffAccessDenied, StaffPermission, require_staff_permission
from .gateway import API, PUBLIC, staff_session_current
from .budget import Payroll, authorize_staff

PATH = "/api/v1/staff/clients/registration-payroll-check"
CAPABILITY = "/api/v1/staff/clients/registration-payroll-capability"
FIELDS = frozenset({"given_names", "surname", "date_of_birth", "national_id", "employee_no", "branch_id"})
FILES = frozenset({"identity", "payslip"})
MAX_DOCUMENT = 25 * 1024 * 1024
MAX_REQUEST = MAX_DOCUMENT * 2 + 16384
MIMES = {"application/pdf": (b"%PDF-", "pdf"), "image/jpeg": (b"\xff\xd8\xff", "jpg"),
         "image/png": (b"\x89PNG\r\n\x1a\n", "png")}


def reply(status, data=None):
    return JSONResponse(data if data is not None else {"code": "PAYROLL_REVIEW_UNAVAILABLE"},
        status_code=status, headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"})


class InvalidUpload(ValueError):
    pass


class Oversized(InvalidUpload):
    pass


class ReviewUpload:
    """Bounded multipart parser with no temporary upload files.

    Owned file buffers are cleared on every exit. Python, HTTPX, the browser
    and transport may have intermediate copies; this is not forensic erasure.
    The actual LoanHub handler remains responsible for full type/malware/OCR.
    """
    def __init__(self, boundary):
        self.fields, self.files, self.headers = {}, {}, {}
        self.field, self.value, self.data = bytearray(), bytearray(), bytearray()
        self.name, self.mime, self.ended = None, None, False
        self.parser = MultipartParser(boundary, {
            "on_part_begin": self.begin,
            "on_header_field": self.header_field,
            "on_header_value": self.header_value,
            "on_header_end": self.header_end,
            "on_headers_finished": self.headers_finished,
            "on_part_data": self.part_data,
            "on_part_end": self.part_end,
            "on_end": self.end,
        })

    @staticmethod
    def append(buffer, data, start, end, limit):
        if len(buffer) + end - start > limit:
            raise Oversized("Part exceeds size limit")
        buffer.extend(memoryview(data)[start:end])

    @staticmethod
    def wipe(buffer):
        if buffer:
            buffer[:] = b"\0" * len(buffer)
            buffer.clear()

    def begin(self):
        self.headers.clear()
        self.name, self.mime = None, None
        self.data = bytearray()

    def header_field(self, data, start, end):
        self.append(self.field, data, start, end, 64)

    def header_value(self, data, start, end):
        self.append(self.value, data, start, end, 512)

    def header_end(self):
        key = bytes(self.field).lower()
        if key not in (b"content-disposition", b"content-type", b"content-transfer-encoding") or key in self.headers:
            raise InvalidUpload("Unexpected part header")
        self.headers[key] = bytes(self.value)
        self.field.clear()
        self.value.clear()

    def headers_finished(self):
        disposition, params = parse_options_header(self.headers.get(b"content-disposition"))
        if disposition != b"form-data" or b"name" not in params:
            raise InvalidUpload("Invalid multipart form")
        self.name = params[b"name"].decode("ascii")
        if self.name in self.fields or self.name in self.files:
            raise InvalidUpload("Duplicate form field")
        if self.name in FIELDS:
            if (set(params) != {b"name"} or self.files or
                    self.headers.get(b"content-type", b"text/plain; charset=utf-8").lower() != b"text/plain; charset=utf-8" or
                    self.headers.get(b"content-transfer-encoding", b"binary").lower() != b"binary"):
                raise InvalidUpload("Unexpected field metadata or order")
        elif self.name in FILES:
            if (set(params) != {b"name", b"filename"} or set(self.fields) != FIELDS or
                    b"content-transfer-encoding" in self.headers):
                raise InvalidUpload("Upload requires complete metadata first")
            self.mime = self.headers.get(b"content-type", b"").decode("ascii")
            if self.mime not in MIMES:
                raise InvalidUpload("Unsupported document type")
        else:
            raise InvalidUpload("Unexpected form part")

    def part_data(self, data, start, end):
        self.append(self.data, data, start, end, MAX_DOCUMENT if self.mime else 512)

    def part_end(self):
        if not self.data:
            raise InvalidUpload("Empty form part")
        if self.mime:
            magic, extension = MIMES[self.mime]
            if not self.data.startswith(magic):
                raise InvalidUpload("Document type mismatch")
            self.files[self.name] = ("document." + extension, self.data, self.mime)
        else:
            self.fields[self.name] = self.data.decode("utf-8", errors="strict")
            self.wipe(self.data)

    def end(self):
        self.ended = True

    def finish(self):
        self.parser.finalize()
        if not self.ended or set(self.fields) != FIELDS or set(self.files) != FILES:
            raise InvalidUpload("Incomplete form")
        f = self.fields
        if (any(not 1 <= len(f[k]) <= 160 or f[k] != f[k].strip() or
                any(ord(c) < 32 or ord(c) == 127 for c in f[k]) for k in ("given_names", "surname"))
                or not re.fullmatch(r"[0-9]{12}", f["national_id"]) or f["national_id"] == "0" * 12
                or not re.fullmatch(r"[0-9]{1,100}", f["employee_no"])
                or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", f["date_of_birth"])):
            raise InvalidUpload("Invalid registration fields")
        branch = UUID(f["branch_id"])
        dob = date.fromisoformat(f["date_of_birth"])
        if str(branch) != f["branch_id"] or not branch.int or not date(1900, 1, 1) <= dob < datetime.now(timezone(timedelta(hours=2))).date():
            raise InvalidUpload("Invalid registration scope")
        return branch

    def clear(self):
        for _, raw, _ in self.files.values():
            self.wipe(raw)
        self.wipe(self.data)
        self.fields.clear()
        self.files.clear()
        self.headers.clear()
        self.field.clear()
        self.value.clear()
        self.parser = None


class PayrollReviewService:
    """Explicitly bound synthetic service. Scope seals never expose PII.

    The LoanHub receipt binds the actual documents, employee, verified
    names/date of birth and branch. This additional MAC binds income to the
    exact staff session, tenant, role and branch for affordability review.
    """
    def __init__(self, *, company, key, transport):
        if (not isinstance(company, UUID) or not company.int or
                not isinstance(key, bytes) or len(key) != 32 or
                type(transport) is not httpx.MockTransport):
            raise ValueError("Synthetic payroll review configuration required")
        self.company, self._key, self._transport = company, key, transport
        self.slots = BoundedSemaphore(2)

    def scope(self, staff, record, branch, income):
        if staff.company_id != self.company or not isinstance(branch, UUID):
            raise ValueError("Invalid payroll scope")
        raw = json.dumps(["batlokoa-payroll-review-v1", str(self.company), str(staff.user_id),
            staff.role, str(branch), str(record.logout_event_id), record.access_token, record.csrf_token,
            income.model_dump()], sort_keys=True, separators=(",", ":")).encode()
        return hmac.digest(self._key, raw, "sha256").hex()

    def accepts(self, staff, record, branch, income, seal):
        try:
            return isinstance(seal, str) and hmac.compare_digest(seal, self.scope(staff, record, branch, income))
        except (ValueError, TypeError, AttributeError):
            return False

    def verify(self, cfg, cookie, record, staff, branch, upload):
        try:
            if not staff_session_current(cfg, cookie, record):
                return reply(401)
            files = {name: (filename, bytes(raw), mime) for name, (filename, raw, mime) in upload.files.items()}
            with httpx.Client(transport=self._transport, trust_env=False, follow_redirects=False, timeout=55) as client:
                result = client.post(API + "/api/v1/company-clients/registration-payroll-check",
                    data=upload.fields, files=files,
                    headers={"Authorization": "Bearer " + record.access_token,
                             "X-Company-ID": str(self.company), "X-Active-Role": staff.role.lower(),
                             "Accept": "application/json", "Cache-Control": "no-store"})
            if not staff_session_current(cfg, cookie, record):
                return reply(401)
            if result.status_code in (401, 403, 409, 413, 415, 422, 429):
                return reply(result.status_code)
            if (result.status_code != 200 or len(result.content) > 4096 or
                    result.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"):
                return reply(502)
            data = result.json()
            if (not isinstance(data, dict) or set(data) != {"ok", "proof", "expires_at", "income"} or
                    data.get("ok") is not True or type(data.get("expires_at")) is not int):
                return reply(502)
            if data["income"] is None:
                return reply(422)
            income = Payroll.model_validate(data["income"])
            expiry = data["expires_at"]
            now = time()
            if (data["proof"] != income.receipt or int(income.receipt.split(".")[0]) != expiry or
                    not now < expiry <= now + 900 or Decimal(income.net) <= 0 or
                    Decimal(income.gross) != Decimal(income.net) + Decimal(income.deductions)):
                return reply(422)
            seal = self.scope(staff, record, branch, income)
            return reply(200, {"ok": True, "proof": income.receipt, "expires_at": expiry,
                               "income": income.model_dump(), "review_scope": seal})
        except StaffVerificationTemporary:
            return reply(503)
        except Exception:
            return reply(502)


def request_auth(request):
    headers = request.headers
    csrf = headers.get("x-csrf-token", "")
    if (headers.get("origin") != PUBLIC or headers.get("sec-fetch-site") != "same-origin"
            or not csrf or not csrf.isascii() or csrf != request.cookies.get("__Host-batlokoa_staff_csrf")
            or request.query_params or any(k in headers for k in (
                "authorization", "x-company-id", "x-active-role", "x-branch-id", "x-borrower-id"))):
        return reply(403)
    cookie = request.cookies.get("__Host-batlokoa_staff_session")
    return (cookie, csrf) if cookie else reply(401)


def install(app, cfg, company, review):
    if type(review) is not PayrollReviewService or review.company != company:
        raise ValueError("Mismatched synthetic payroll review")
    @app.post(CAPABILITY, include_in_schema=False)
    async def capability(request: Request):
        authorization = request_auth(request)
        if not isinstance(authorization, tuple):
            return authorization
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return reply(415)
        # Small, explicit branch check; never triggers a provider call.
        raw = bytearray()
        try:
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 256:
                    return reply(413)
                raw.extend(chunk)
            data = json.loads(raw)
            if not isinstance(data, dict) or set(data) != {"branch_id"}:
                return reply(422)
            branch = UUID(data["branch_id"])
            if not branch.int or str(branch) != data["branch_id"]:
                return reply(422)
        except (ValueError, TypeError, AttributeError):
            return reply(422)
        cookie, csrf = authorization
        access = await run_in_threadpool(authorize_staff, cfg, company, cookie, csrf, branch)
        if not isinstance(access, tuple):
            return access
        try:
            if not await run_in_threadpool(staff_session_current, cfg, cookie, access[0]):
                return reply(401)
        except StaffVerificationTemporary:
            return reply(503)
        return reply(200, {"available": True, "synthetic_only": True, "can_submit": False})

    @app.post(PATH, include_in_schema=False)
    async def payroll(request: Request):
        authorization = request_auth(request)
        if not isinstance(authorization, tuple):
            return authorization
        cookie, csrf = authorization
        access = await run_in_threadpool(authorize_staff, cfg, company, cookie, csrf)
        if not isinstance(access, tuple):
            return access
        record, staff = access
        if not review.slots.acquire(blocking=False):
            return reply(429)
        upload = None
        try:
            media, options = parse_options_header(request.headers.get("content-type"))
            boundary = options.get(b"boundary", b"")
            if (media != b"multipart/form-data" or set(options) != {b"boundary"} or
                    not re.fullmatch(rb"[A-Za-z0-9'()+_,./:=?\-]{1,70}", boundary)):
                return reply(415)
            length = request.headers.get("content-length")
            if length is not None and (not length.isdigit() or int(length) > MAX_REQUEST):
                return reply(413)
            upload = ReviewUpload(boundary)
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_REQUEST:
                    return reply(413)
                if upload.parser.write(chunk) != len(chunk):
                    return reply(422)
            branch = upload.finish()
            require_staff_permission(staff, expected_company_id=company, branch_id=branch,
                                     permission=StaffPermission.REGISTER_CLIENT)
            return await run_in_threadpool(review.verify, cfg, cookie, record, staff, branch, upload)
        except Oversized:
            return reply(413)
        except StaffAccessDenied:
            return reply(403)
        except Exception:
            return reply(422)
        finally:
            if upload is not None:
                upload.clear()
            review.slots.release()
