"""Production HTTP adapter; release approval is intentionally not granted here."""
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import ValidationError

from core.access_control import TenantContext, get_tenant_context
from database.config.config import settings
from database.session import SessionLocal
from database.schemas.full_new_only_client_capture import FullNewOnlyClientCapture
from routers.batlokoa_new_only_registration_command import (
    NewOnlyClientReceipt, execute_registration_http_contract,
)
from services.batlokoa_new_only_registration_command import submit_new_only_client

router = APIRouter(prefix="/batlokoa/registration", tags=["Batlokoa Registration"])


def production_release_approved() -> bool:
    """Separate reviewed release required; no environment-only activation."""
    return False


def production_registration_ready() -> bool:
    """Shared readiness decision; never exposes the fingerprint secret."""
    secret = settings.NEW_CLIENT_REGISTRATION_FINGERPRINT_SECRET
    return production_release_approved() is True and bool(
        secret and len(secret.encode("utf-8")) >= 32
    )


@router.post("/clients", response_model=NewOnlyClientReceipt, status_code=201)
async def register_client(
    request: Request,
    context: TenantContext = Depends(get_tenant_context),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> NewOnlyClientReceipt:
    unavailable = HTTPException(
        status_code=503, detail={"code": "NEW_ONLY_REGISTRATION_NOT_RELEASED"},
    )
    if not production_registration_ready():
        raise unavailable
    secret = settings.NEW_CLIENT_REGISTRATION_FINGERPRINT_SECRET
    if not secret or len(secret.encode("utf-8")) < 32:
        raise unavailable
    # Reject oversized or invalid bodies without reflecting applicant values.
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 65536:
            raise HTTPException(status_code=413, detail={"code": "REGISTRATION_BODY_TOO_LARGE"})
        body.extend(chunk)
    try:
        payload = FullNewOnlyClientCapture.model_validate_json(body)
    except (ValidationError, ValueError):
        raise HTTPException(status_code=422, detail={"code": "REGISTRATION_REJECTED"}) from None
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(
        execute_registration_http_contract,
        payload=payload, context=context, idempotency_key=idempotency_key,
        fingerprint_secret=secret.encode("utf-8"), session_factory=SessionLocal,
        writer=submit_new_only_client, unavailable=unavailable,
        independently_approved_release=True,
    )
