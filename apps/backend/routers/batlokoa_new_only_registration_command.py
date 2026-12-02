"""Proposed Batlokoa new-only registration API — NOT included in api_router.

A future reviewed release must explicitly mount this router and replace the
non-activating release gate. Until then NO production client write is possible.
The request schema is lossless and the response never includes client PII.
"""
from __future__ import annotations

from typing import Callable, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.access_control import TenantContext, get_tenant_context
from database.schemas.full_new_only_client_capture import FullNewOnlyClientCapture
from services.batlokoa_new_only_registration_command import (
    BatlokoaRegistrationNotReleased, BatlokoaNewClientReceipt,
)
from services.atomic_new_client_registration import AtomicRegistrationUnavailable
from services.full_new_only_client_staging import FullNewOnlyStagingUnavailable
from services.new_client_registration_idempotency import IdempotencyConflict, IdempotencyUnavailable

router = APIRouter(prefix="/batlokoa/registration", tags=["Batlokoa Registration"])


class NewOnlyClientReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    # Batlokoa's fail-closed Save Client parser requires explicit proof,
    # not merely an account UUID from an ambiguous response.
    registered: Literal[True] = True
    client_account_id: UUID
    replayed: bool


def execute_registration_http_contract(
    *,
    payload: FullNewOnlyClientCapture,
    context: TenantContext,
    idempotency_key: str | None,
    fingerprint_secret: bytes,
    session_factory: Callable[[], Session],
    writer: Callable[..., BatlokoaNewClientReceipt],
    unavailable: HTTPException,
    independently_approved_release: bool = False,
) -> NewOnlyClientReceipt:
    """Shared HTTP mapping; never grants release authority itself.

    Only an independently authorized server-side caller may invoke the
    writer. The production draft remains unmounted and permanently denied.
    """
    if independently_approved_release is not True:
        raise unavailable
    if not isinstance(fingerprint_secret, bytes) or len(fingerprint_secret) < 32:
        raise unavailable
    if not isinstance(idempotency_key, str) or not (
        16 <= len(idempotency_key) <= 128
    ) or not all(
        c.isascii() and (c.isalnum() or c in "-_.")
        for c in idempotency_key
    ):
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_IDEMPOTENCY_KEY"},
        )
    try:
        receipt = writer(
            context=context,
            payload=payload,
            idempotency_key=idempotency_key,
            fingerprint_secret=fingerprint_secret,
            session_factory=session_factory,
            independently_approved_release=independently_approved_release,
        )
    except IdempotencyConflict:
        raise HTTPException(
            status_code=409, detail={"code": "REGISTRATION_CONFLICT"},
        ) from None
    except IntegrityError:
        raise HTTPException(
            status_code=409, detail={"code": "REGISTRATION_CONFLICT"},
        ) from None
    except (ValueError, FullNewOnlyStagingUnavailable):
        raise HTTPException(
            status_code=422, detail={"code": "REGISTRATION_REJECTED"},
        ) from None
    except (
        AtomicRegistrationUnavailable, IdempotencyUnavailable,
        BatlokoaRegistrationNotReleased,
    ):
        raise unavailable from None
    except Exception:
        # Do not return SQL errors, borrower values or financial details.
        raise unavailable from None
    return NewOnlyClientReceipt(
        client_account_id=receipt.client_account_id,
        replayed=receipt.replayed,
    )


def _approved_production_release() -> bool:
    """Explicit deny: no environment variable, browser field or flag overrides it."""
    return False


@router.post(
    "/clients",
    response_model=NewOnlyClientReceipt,
    status_code=status.HTTP_201_CREATED,
)
def create_new_only_client(
    payload: FullNewOnlyClientCapture,
    context: TenantContext = Depends(get_tenant_context),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> NewOnlyClientReceipt:
    """Draft contract only — never mounted on the live API router.

    Authentication/tenant resolution remains a dependency even for a disabled
    endpoint. A future production implementation needs a dedicated session,
    independently approved migration and the validated command adapter.
    """
    if not _approved_production_release():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "NEW_ONLY_REGISTRATION_NOT_RELEASED"},
        )
    # In the draft the gate is permanently false. This explicit fallback
    # protects against accidental reassignment/mocking of the gate.
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={"code": "NEW_ONLY_REGISTRATION_NOT_RELEASED"},
    )
