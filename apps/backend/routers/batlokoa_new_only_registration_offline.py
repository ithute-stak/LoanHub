"""Disposable PostgreSQL-only HTTP certification for Batlokoa Save Client.

This router is intentionally NEVER included in api.v1.router and has no
production activation path. It lets an explicitly acknowledged, isolated
*_sandbox database exercise the real new-only atomic command through HTTP.

Never mount this module in a live application. The normal registration
endpoint stays unmounted and hard-denied until an independent release.
"""
from __future__ import annotations

import os
from typing import Callable

from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.access_control import TenantContext, get_tenant_context
from database.schemas.full_new_only_client_capture import FullNewOnlyClientCapture
from routers.batlokoa_new_only_registration_command import (
    NewOnlyClientReceipt, execute_registration_http_contract,
)
from services.batlokoa_new_only_registration_command import (
    submit_new_only_client,
)

ACK_ENV = "LOANHUB_REGISTRATION_E2E_ACK"
ACK_VALUE = "isolated_disposable_database"


def build_offline_certification_router(
    *, session_factory: Callable[[], Session], fingerprint_secret: bytes,
) -> APIRouter:
    """Construct a test-only router; no production route registry imports it.

    The sandbox check takes place before invoking the real command. Two
    independent guards (operator ACK and actual PostgreSQL database name)
    cannot be supplied through HTTP headers or the request body.
    """
    router = APIRouter(
        prefix="/batlokoa/registration",
        tags=["Offline Registration Certification"],
    )

    @router.post(
        "/clients", response_model=NewOnlyClientReceipt,
        status_code=status.HTTP_201_CREATED,
    )
    def submit_certification_registration(
        payload: FullNewOnlyClientCapture,
        context: TenantContext = Depends(get_tenant_context),
        idempotency_key: str | None = Header(
            default=None, alias="Idempotency-Key",
        ),
    ) -> NewOnlyClientReceipt:
        unavailable = HTTPException(
            status_code=503,
            detail={"code": "OFFLINE_CERTIFICATION_UNAVAILABLE"},
        )
        if os.environ.get(ACK_ENV) != ACK_VALUE:
            raise unavailable
        if not isinstance(fingerprint_secret, bytes) or len(fingerprint_secret) < 32:
            raise unavailable
        # Inspection has its own read-only transaction; the real writer uses
        # a fresh dedicated transaction only after the database is proven
        # to be a disposable sandbox.
        try:
            with session_factory() as check:
                bind = check.get_bind()
                if bind is None or bind.dialect.name != "postgresql":
                    raise unavailable
                with check.begin():
                    check.execute(text("SET TRANSACTION READ ONLY"))
                    database_name = check.execute(
                        text("SELECT current_database()")
                    ).scalar_one()
            if (
                not isinstance(database_name, str)
                or not database_name.endswith("_sandbox")
            ):
                raise unavailable
        except HTTPException:
            raise
        except Exception:
            raise unavailable from None

        return execute_registration_http_contract(
            payload=payload,
            context=context,
            idempotency_key=idempotency_key,
            fingerprint_secret=fingerprint_secret,
            session_factory=session_factory,
            writer=submit_new_only_client,
            unavailable=unavailable,
            independently_approved_release=True,  # isolated sandbox only
        )

    return router
