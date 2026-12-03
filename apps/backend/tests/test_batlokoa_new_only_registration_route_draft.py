"""Future client-write route is explicit, private and non-activating."""
from datetime import date
from uuid import uuid4

import pytest
from fastapi import HTTPException

from api.v1.router import api_router
from database.models.enums import EmploymentStatus, Gender
from database.schemas.full_new_only_client_capture import FullNewOnlyClientCapture
from routers.batlokoa_new_only_registration_command import (
    create_new_only_client,
    router,
)


def _synthetic_payload():
    return FullNewOnlyClientCapture(
        branch_id=uuid4(), first_name="Test", last_name="Applicant",
        phone="59995555", date_of_birth=date(1990, 1, 1),
        national_id="TEST-ONLY-NOT-A-REAL-ID", gender=Gender.FEMALE,
        district="Maseru", employment_status=EmploymentStatus.EMPLOYED,
        consent_to_share_profile=True, consent_to_credit_checks=True,
    )


def test_only_production_adapter_is_mounted_in_public_loanhub_api():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from core.access_control import get_tenant_context
    app = FastAPI()
    app.include_router(api_router, prefix="/api/v1")
    app.dependency_overrides[get_tenant_context] = lambda: None
    with TestClient(app) as client:
        response = client.post("/api/v1/batlokoa/registration/clients", content=b"invalid-json")
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "NEW_ONLY_REGISTRATION_NOT_RELEASED"}}
    assert "/api/v1/batlokoa/registration/clients" in app.openapi()["paths"]
    assert any(
        getattr(route, "path", "") == "/batlokoa/registration/clients"
        and route.methods == {"POST"} for route in router.routes
    )


def test_draft_route_rejects_even_valid_complete_registration():
    with pytest.raises(HTTPException) as error:
        create_new_only_client(
            payload=_synthetic_payload(),
            context=None,
            idempotency_key="synthetic-replay-key-0001",
        )
    assert error.value.status_code == 503
    assert error.value.detail == {"code": "NEW_ONLY_REGISTRATION_NOT_RELEASED"}


def test_draft_route_rejects_without_idempotency_key():
    with pytest.raises(HTTPException) as error:
        create_new_only_client(
            payload=_synthetic_payload(),
            context=None, idempotency_key=None,
        )
    assert error.value.status_code == 503


def test_shared_http_contract_denies_without_independent_release():
    from unittest.mock import MagicMock
    from routers.batlokoa_new_only_registration_command import execute_registration_http_contract

    writer, factory = MagicMock(), MagicMock()
    with pytest.raises(HTTPException) as error:
        execute_registration_http_contract(
            payload=_synthetic_payload(), context=None,
            idempotency_key="synthetic-replay-key-0001",
            fingerprint_secret=b"x" * 48, session_factory=factory,
            writer=writer, unavailable=HTTPException(status_code=503),
        )
    assert error.value.status_code == 503
    writer.assert_not_called()
    factory.assert_not_called()


def test_draft_still_denies_even_if_gate_is_mocked(monkeypatch):
    from routers import batlokoa_new_only_registration_command as command
    monkeypatch.setattr(command, "_approved_production_release", lambda: True)
    with pytest.raises(HTTPException) as error:
        command.create_new_only_client(
            payload=_synthetic_payload(), context=None,
            idempotency_key="synthetic-replay-key-0001",
        )
    assert error.value.status_code == 503

def test_production_adapter_denies_before_reading_body():
    import asyncio
    from unittest.mock import MagicMock
    from routers.batlokoa_new_only_registration_production import register_client
    request = MagicMock()
    with pytest.raises(HTTPException) as error:
        asyncio.run(register_client(request, context=None, idempotency_key=None))
    assert error.value.status_code == 503
    request.stream.assert_not_called()
