from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import httpx

from database.config.config import settings
from integrations.cdas_contracts import (
    parse_money,
    provider_money,
    validate_deduction,
    validate_deduction_write,
    validate_deductions,
    validate_document,
    validate_employee,
)
from integrations.cdas_session import CdasSessionBroker, CdasSessionBrokerError, CdasSharedSession


@dataclass(slots=True)
class CdasError(Exception):
    status_code: int
    message: str
    details: Any = None

    def __str__(self) -> str:
        return self.message


class CdasConfigurationError(CdasError):
    pass

CDAS_PROVIDER_ERROR_CATALOG: dict[int, dict[str, Any]] = {
    401: {"code": "TOKEN_MAX_AGE_EXPIRED", "category": "authentication", "retryable": True, "action": "Re-authenticate and retry read-only requests only."},
    402: {"code": "TOKEN_IDLE_EXPIRED", "category": "authentication", "retryable": True, "action": "Re-authenticate and retry read-only requests only."},
    406: {"code": "INVALID_TOKEN_FORMAT", "category": "authentication", "retryable": True, "action": "Discard the cached session and obtain a fresh token."},
    417: {"code": "AUTHORIZATION_TOKEN_MISSING", "category": "authentication", "retryable": True, "action": "Obtain a fresh authenticated session."},
    419: {"code": "SESSION_INACTIVE", "category": "authentication", "retryable": True, "action": "Obtain a fresh authenticated session; never replay an uncertain mutation automatically."},
    429: {"code": "PROVIDER_RATE_LIMIT", "category": "rate_limit", "retryable": False, "action": "Stop provider traffic and wait for the provider allowance to reset."},
    495: {"code": "DEDUCTION_MODIFICATION_DISALLOWED", "category": "business_rule", "retryable": False, "action": "Read the current deduction state and choose the documented lifecycle action."},
    496: {"code": "INVALID_INSTALLMENT_COUNT", "category": "validation", "retryable": False, "action": "Provide a non-zero installment count."},
    497: {"code": "INVALID_EFFECTIVE_MONTH", "category": "validation", "retryable": False, "action": "Correct the effective month/date before resubmission."},
    498: {"code": "ITEM_CODE_OWNERSHIP_MISMATCH", "category": "configuration", "retryable": False, "action": "Verify the Platform Owner configured the Item Code assigned to this company."},
    499: {"code": "DEDUCTION_EXCEEDS_AFFORDABILITY", "category": "affordability", "retryable": False, "action": "Reduce the deduction or re-check the employee's available affordability."},
}


def cdas_error_semantics(status_code: int, payload: Any = None, *, path: str | None = None) -> dict[str, Any]:
    message = CdasClient._message(payload, "").casefold()
    if status_code == 406 and (path == CdasClient.DOCUMENT_PATH or "report" in message) and ("not ready" in message or "not available" in message):
        return {"code": "CDAS_DOCUMENT_NOT_READY", "category": "document", "retryable": False, "action": "The CDAS report is not ready; check availability later without repeated authentication attempts."}

    return dict(CDAS_PROVIDER_ERROR_CATALOG.get(
        int(status_code),
        {
            "code": "CDAS_PROVIDER_ERROR",
            "category": "provider",
            "retryable": False,
            "action": "Review the provider response and reconcile state before another mutation.",
        },
    ))




@dataclass(slots=True)
class _TokenState:
    value: str
    obtained_at: datetime
    last_used_at: datetime


class CdasClient:
    """Request-driven CDAS client with optional cross-worker session coordination."""

    LOGIN_PATH = "/api/security/login"
    EMPLOYEE_DETAILS_PATH = "/api/employee/getDetails"
    AFFORDABILITY_PATH = "/api/employee/check-affordability"
    ALL_DEDUCTIONS_PATH = "/api/policy/view-all-deduction"
    OWN_DEDUCTIONS_PATH = "/api/policy/view-deduction"
    ADD_UPDATE_DEDUCTION_PATH = "/api/policy/add-update-deduction"
    ACTIVE_APPROVED_DEDUCTION_PATH = "/api/policy/get-active-and-approved-deduction"
    MODIFY_ACTIVE_DEDUCTION_PATH = "/api/policy/modify-active-deduction"
    SETTLED_DEDUCTION_PATH = "/api/policy/settled-deduction"
    DOCUMENT_PATH = "/api/policy/get_document"

    _TOKEN_MAX_AGE = timedelta(hours=7, minutes=50)
    _TOKEN_IDLE_AGE = timedelta(minutes=9)
    _SESSION_EXPIRED_STATUS_CODES = {401, 402, 403, 419}
    _SESSION_AUTH_ERROR_MARKERS = (
        "authorization token is missing",
        "authorization token missing",
        "authorization token has expired",
        "authorization token expired",
        "invalid authorization token",
        "token is missing",
        "token missing",
        "token has expired",
        "token expired",
        "invalid token",
        "unauthorized",
    )

    def __init__(
        self,
        *,
        base_url: str | None = None,
        username: str | None = None,
        password: str | None = None,
        timeout_seconds: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        request_guard: Callable[[], None] | None = None,
        session_broker: CdasSessionBroker | None = None,
    ) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.username = username
        self.password = password
        self.timeout_seconds = timeout_seconds or settings.CDAS_TIMEOUT_SECONDS
        self.transport = transport
        self.request_guard = request_guard
        self.session_broker = session_broker
        self._token: _TokenState | None = None
        self._token_lock = asyncio.Lock()
        self._session_cookies = httpx.Cookies()

    def _require_configuration(self) -> None:
        if not self.base_url or not self.username or not self.password:
            raise CdasConfigurationError(503, "CDAS authentication credentials are incomplete")

    def _reserve_request(self) -> None:
        if self.request_guard is not None:
            self.request_guard()

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @classmethod
    def _session_is_fresh(cls, session: CdasSharedSession) -> bool:
        now = cls._now()
        return (
            now - session.obtained_at < cls._TOKEN_MAX_AGE
            and now - session.last_used_at < cls._TOKEN_IDLE_AGE
        )

    def _token_is_fresh(self) -> bool:
        if self._token is None:
            return False
        return self._session_is_fresh(
            CdasSharedSession(
                token=self._token.value,
                cookies={},
                obtained_at=self._token.obtained_at,
                last_used_at=self._token.last_used_at,
            )
        )

    def _shared_snapshot(self) -> CdasSharedSession | None:
        if self._token is None:
            return None
        return CdasSharedSession(
            token=self._token.value,
            cookies={str(key): str(value) for key, value in self._session_cookies.items()},
            obtained_at=self._token.obtained_at,
            last_used_at=self._token.last_used_at,
        )

    def _apply_shared_session(self, session: CdasSharedSession) -> None:
        self._token = _TokenState(session.token, session.obtained_at, session.last_used_at)
        cookies = httpx.Cookies()
        cookies.update(session.cookies)
        self._session_cookies = cookies

    async def _load_shared_token(self) -> str | None:
        if self.session_broker is None:
            return None
        try:
            session = await self.session_broker.load()
        except CdasSessionBrokerError as exc:
            raise CdasError(503, "CDAS shared session coordination is unavailable") from exc
        if session is None or not self._session_is_fresh(session):
            return None
        self._apply_shared_session(session)
        return session.token

    async def _save_shared_session(self, *, strict: bool) -> None:
        if self.session_broker is None:
            return
        snapshot = self._shared_snapshot()
        if snapshot is None:
            return
        try:
            await self.session_broker.save(snapshot)
        except CdasSessionBrokerError as exc:
            if strict:
                raise CdasError(503, "CDAS shared session could not be persisted") from exc

    async def _invalidate_session(self, *, clear_shared: bool) -> None:
        self._token = None
        self._session_cookies = httpx.Cookies()
        if clear_shared and self.session_broker is not None:
            try:
                await self.session_broker.clear()
            except CdasSessionBrokerError:
                # A provider mutation is never replayed merely because cache
                # cleanup failed. A later request will still be gated by Redis.
                pass

    @staticmethod
    def _decode_response(response: httpx.Response) -> Any:
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            return response.text.strip()

    @staticmethod
    def _message(payload: Any, fallback: str) -> str:
        if isinstance(payload, dict):
            for key in ("message", "Message", "detail", "Detail", "error", "Error"):
                if payload.get(key):
                    return str(payload[key])
        if isinstance(payload, list) and payload:
            return "; ".join(str(item) for item in payload)
        return payload if isinstance(payload, str) and payload else fallback

    @classmethod
    def _is_session_auth_failure(cls, status_code: int, payload: Any) -> bool:
        if status_code in cls._SESSION_EXPIRED_STATUS_CODES:
            return True
        if status_code < 400:
            return False
        message = cls._message(payload, "").strip().casefold()
        return any(marker in message for marker in cls._SESSION_AUTH_ERROR_MARKERS)

    @staticmethod
    def _require_employee_number(employee_no: str) -> str:
        normalized = employee_no.strip()
        if not normalized:
            raise CdasError(422, "Employee number is required")
        return normalized

    @classmethod
    def _json_payload(cls, value: Any) -> Any:
        if isinstance(value, Decimal):
            return provider_money(value)
        if isinstance(value, dict):
            return {key: cls._json_payload(item) for key, item in value.items()}
        if isinstance(value, list):
            return [cls._json_payload(item) for item in value]
        if isinstance(value, tuple):
            return [cls._json_payload(item) for item in value]
        return value

    async def _perform_login(self) -> str:
        async with httpx.AsyncClient(
            base_url=self.base_url,
            timeout=self.timeout_seconds,
            transport=self.transport,
            cookies=httpx.Cookies(),
        ) as client:
            try:
                self._reserve_request()
                response = await client.post(
                    self.LOGIN_PATH,
                    json={"Username": self.username, "Password": self.password},
                )
                cookies = httpx.Cookies()
                cookies.update(client.cookies)
            except httpx.RequestError as exc:
                raise CdasError(503, "CDAS authentication service is unavailable") from exc

        payload = self._decode_response(response)
        if response.status_code >= 400:
            raise CdasError(
                response.status_code,
                self._message(
                    payload,
                    f"CDAS authentication failed with status {response.status_code}",
                ),
                payload,
            )
        if not isinstance(payload, dict) or "Authorization" not in payload:
            raise CdasError(502, "CDAS authentication returned an invalid response")

        # Never coerce structured provider data into a credential: a malformed
        # login payload must fail closed before it can become an auth header.
        token_value = payload["Authorization"]
        if not isinstance(token_value, str):
            raise CdasError(502, "CDAS authentication returned an invalid authorization token")
        token = token_value.strip()
        if not token:
            raise CdasError(502, "CDAS authentication returned an empty authorization token")
        if any(ord(character) < 32 or ord(character) == 127 for character in token):
            raise CdasError(502, "CDAS authentication returned an invalid authorization token")

        now = self._now()
        self._session_cookies = cookies
        self._token = _TokenState(token, now, now)
        await self._save_shared_session(strict=True)
        return token

    async def authenticate(self, *, force: bool = False) -> str:
        self._require_configuration()
        async with self._token_lock:
            if not force and self._token_is_fresh():
                assert self._token is not None
                return self._token.value

            previous_token = self._token.value if self._token is not None else None

            if not force:
                shared_token = await self._load_shared_token()
                if shared_token:
                    return shared_token

            if self.session_broker is None:
                return await self._perform_login()

            try:
                async with self.session_broker.login_lock():
                    shared_token = await self._load_shared_token()
                    if shared_token and (not force or shared_token != previous_token):
                        return shared_token
                    return await self._perform_login()
            except CdasSessionBrokerError as exc:
                raise CdasError(503, "CDAS shared login coordination is unavailable") from exc

    async def _post_authenticated(
        self,
        path: str,
        *,
        payload: dict[str, Any],
        header_name: str = "Authorization",
        retry_expired_session: bool = True,
    ) -> Any:
        token = await self.authenticate()

        async with httpx.AsyncClient(
            base_url=self.base_url,
            timeout=self.timeout_seconds,
            transport=self.transport,
            cookies=self._session_cookies,
        ) as client:
            try:
                self._reserve_request()
                response = await client.post(
                    path,
                    json=self._json_payload(payload),
                    headers={header_name: token},
                )
                self._session_cookies.update(client.cookies)
            except httpx.RequestError as exc:
                raise CdasError(503, "CDAS service is unavailable") from exc

        response_payload = self._decode_response(response)
        if self._is_session_auth_failure(response.status_code, response_payload):
            if retry_expired_session:
                await self.authenticate(force=True)
                return await self._post_authenticated(
                    path,
                    payload=payload,
                    header_name=header_name,
                    retry_expired_session=False,
                )
            # A mutation must never be replayed automatically. Clear local/shared
            # state so the next explicit action starts with a fresh login.
            await self._invalidate_session(clear_shared=True)

        if response.status_code >= 400:
            raise CdasError(
                response.status_code,
                self._message(
                    response_payload,
                    f"CDAS request failed with status {response.status_code}",
                ),
                response_payload,
            )
        if self._token is not None:
            self._token.last_used_at = self._now()
            await self._save_shared_session(strict=False)
        return response_payload

    async def get_employee_details(self, employee_no: str) -> dict[str, str | None]:
        employee, _ = await self._employee_response(employee_no)
        return employee

    async def get_registration_identity(self, employee_no: str) -> dict[str, str | None]:
        # NID is optional in provider responses. Never expose it via general employee details.
        employee, nid = await self._employee_response(employee_no)
        return {"EmployeeNo": employee["EmployeeNo"], "NID": nid}

    async def _employee_response(self, employee_no: str):
        employee_no = self._require_employee_number(employee_no)
        payload = await self._post_authenticated(
            self.EMPLOYEE_DETAILS_PATH,
            payload={"EmployeeNo": employee_no},
        )
        try:
            employee = validate_employee(payload)
            values = [v for k, v in payload.items() if k.casefold() == "nid"]
            nid = values[0].strip() if len(values) == 1 and isinstance(values[0], str) else None
            return employee, nid
        except ValueError as exc:
            raise CdasError(502, str(exc), payload) from exc

    async def check_affordability(self, employee_no: str) -> Decimal:
        employee_no = self._require_employee_number(employee_no)
        payload = await self._post_authenticated(
            self.AFFORDABILITY_PATH,
            payload={"EmployeeNo": employee_no},
            header_name="Token",
        )
        try:
            amount = parse_money(payload)
            if not amount.is_finite() or amount < 0:
                raise ValueError("CDAS affordability must be a finite, non-negative amount")
            return amount
        except ValueError as exc:
            raise CdasError(502, "CDAS affordability check returned an invalid response", payload) from exc

    async def view_all_deductions(self, employee_no: str) -> list[dict[str, Any]]:
        employee_no = self._require_employee_number(employee_no)
        payload = await self._post_authenticated(
            self.ALL_DEDUCTIONS_PATH,
            payload={"EmployeeNo": employee_no},
            header_name="Token",
        )
        try:
            return validate_deductions(payload)
        except ValueError as exc:
            raise CdasError(502, str(exc), payload) from exc

    async def view_own_deductions(
        self,
        employee_no: str,
        deduction_status: int,
    ) -> list[dict[str, Any]]:
        employee_no = self._require_employee_number(employee_no)
        if deduction_status < 1 or deduction_status > 10:
            raise CdasError(422, "Deduction status must be between 1 and 10")
        payload = await self._post_authenticated(
            self.OWN_DEDUCTIONS_PATH,
            payload={
                "EmployeeNo": employee_no,
                "DeductionStatus": deduction_status,
            },
            header_name="Token",
        )
        try:
            return validate_deductions(payload)
        except ValueError as exc:
            raise CdasError(502, str(exc), payload) from exc

    @staticmethod
    def _verify_mutation_identity(response: dict[str, Any], request: dict[str, Any], *, require_existing_id: bool) -> dict[str, Any]:
        requested_employee = str(request.get("EmployeeNo") or "").strip()
        returned_employee = str(response.get("EmployeeNo") or "").strip()
        if not requested_employee or returned_employee.casefold() != requested_employee.casefold():
            raise CdasError(502, "CDAS acknowledgement employee number does not match the request", response)
        if require_existing_id:
            try:
                requested_id = int(request["DeductionID"])
            except (KeyError, TypeError, ValueError) as exc:
                raise CdasError(422, "A valid existing CDAS DeductionID is required", request) from exc
            if requested_id <= 0 or response.get("DeductionID") != requested_id:
                raise CdasError(502, "CDAS acknowledgement deduction ID does not match the request", response)
        return response

    async def add_update_deduction(self, request_payload: dict[str, Any]) -> dict[str, Any]:
        payload = await self._post_authenticated(
            self.ADD_UPDATE_DEDUCTION_PATH,
            payload=request_payload,
            header_name="Token",
            retry_expired_session=False,
        )
        try:
            result = validate_deduction_write(payload)
            return self._verify_mutation_identity(result, request_payload, require_existing_id=int(request_payload.get("RequestType") or 0) != 1)
        except ValueError as exc:
            raise CdasError(502, "CDAS deduction lifecycle request returned an invalid response", payload) from exc

    async def get_active_and_approved_deduction(self, employee_no: str) -> dict[str, Any]:
        employee_no = self._require_employee_number(employee_no)
        payload = await self._post_authenticated(
            self.ACTIVE_APPROVED_DEDUCTION_PATH,
            payload={"EmployeeNo": employee_no},
            header_name="Token",
        )
        try:
            return validate_deduction(payload)
        except ValueError as exc:
            raise CdasError(
                502,
                "CDAS active/approved deduction lookup returned an invalid response",
                payload,
            ) from exc

    async def modify_active_deduction(self, request_payload: dict[str, Any]) -> dict[str, Any]:
        payload = await self._post_authenticated(
            self.MODIFY_ACTIVE_DEDUCTION_PATH,
            payload=request_payload,
            header_name="Token",
            retry_expired_session=False,
        )
        try:
            result = validate_deduction_write(payload)
            return self._verify_mutation_identity(result, request_payload, require_existing_id=True)
        except ValueError as exc:
            raise CdasError(502, "CDAS active deduction modification returned an invalid response", payload) from exc

    async def settle_deduction(self, request_payload: dict[str, Any]) -> dict[str, Any]:
        payload = await self._post_authenticated(
            self.SETTLED_DEDUCTION_PATH,
            payload=request_payload,
            header_name="Token",
            retry_expired_session=False,
        )
        try:
            result = validate_deduction_write(payload)
            return self._verify_mutation_identity(result, request_payload, require_existing_id=True)
        except ValueError as exc:
            raise CdasError(502, "CDAS deduction settlement returned an invalid response", payload) from exc

    async def get_document(self, *, year: int, month: int, document_type: int) -> dict[str, Any]:
        payload = await self._post_authenticated(
            self.DOCUMENT_PATH,
            payload={
                "Year": year,
                "Month": month,
                "DocumentType": document_type,
            },
            header_name="Token",
        )
        try:
            return validate_document(payload)
        except ValueError as exc:
            raise CdasError(502, "CDAS document request returned an invalid response", payload) from exc

    async def check_connection(self) -> None:
        await self.authenticate(force=True)
