from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError


def test_recorded_authorization_does_not_unlock_execution(monkeypatch):
    from routers import cdas_api as api
    context = SimpleNamespace(company_id=uuid4(), user=SimpleNamespace(id=uuid4()))
    draft = SimpleNamespace(id=uuid4(), branch_id=None)
    account = SimpleNamespace(id=uuid4(), borrower_id=uuid4())
    db = MagicMock()
    events = MagicMock()
    events.first.return_value = None
    monkeypatch.setattr(api, "_require_company_manager", lambda ctx: None)
    monkeypatch.setattr(api, "_consent_scope", lambda *args: (draft, account, {"employee_number": "TEST"}))
    monkeypatch.setattr(api, "_consent_events", lambda *args: events)
    payload = api.BulkRecordedAuthorization(account_ids=[account.id], method="verbal",
        expires_at=datetime.now(timezone.utc)+timedelta(days=1), borrower_authorization_confirmed=True)
    assert api.record_bulk_authorization(draft.id, payload, context, db) == {"recorded": 1, "execution_enabled": False}
    row = db.add_all.call_args.args[0][0]
    assert row.evidence["status"] == "recorded_pending_policy"
    events.order_by.return_value.first.return_value = row
    with pytest.raises(HTTPException) as err:
        api._approved_bulk_consent(db, context, draft, account, {"employee_number": "TEST"})
    assert err.value.status_code == 409
    with pytest.raises(ValidationError):
        api.BulkRecordedAuthorization(account_ids=[account.id], method="verbal",
            expires_at=payload.expires_at, borrower_authorization_confirmed=False)
