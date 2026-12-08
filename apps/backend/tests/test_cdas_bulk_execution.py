"""No external connections: test bulk reservation and provider boundaries."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException


def fixture(monkeypatch, environment="test", existing=None):
    from routers import cdas_api as api
    draft = SimpleNamespace(id=uuid4(), branch_id=uuid4(), environment=environment)
    account = SimpleNamespace(id=uuid4(), borrower_id=uuid4())
    context = SimpleNamespace(company_id=uuid4(), user=SimpleNamespace(id=uuid4()))
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = existing
    monkeypatch.setattr(api, "_require_company_manager", lambda ctx: None)
    monkeypatch.setattr(api, "_consent_scope", lambda *args: (draft, account, {"employee_number":"EMP-TEST"}))
    consent=SimpleNamespace(id=uuid4())
    monkeypatch.setattr(api, "_approved_bulk_consent", lambda *args: consent)
    monkeypatch.setattr(api, "_company_cdas_environment", lambda *args: environment)
    monkeypatch.setattr(api, "get_cdas_request_budget_status", lambda *args, **kwargs: {"remaining": 400})
    provider=AsyncMock()
    monkeypatch.setattr(api, "_issue_client_cdas_affordability_report", provider)
    def execute():
        return asyncio.run(api.execute_bulk_client(draft.id, account.id, api.BulkExecuteRequest(confirmed=True, environment=environment), context, db))
    return SimpleNamespace(api=api, db=db, provider=provider, execute=execute, context=context)


def test_existing_reservation_never_repeats_provider(monkeypatch):
    for status in ("reserved", "completed", "uncertain", "failed"):
        env=fixture(monkeypatch, existing=SimpleNamespace(status=status,outcome={}))
        assert env.execute()=={"status":status,"outcome":{},"replayed":True}
        env.provider.assert_not_awaited()
        env.db.add.assert_not_called()


def test_live_blocked_before_reservation_or_provider(monkeypatch):
    env=fixture(monkeypatch, environment="live")
    with pytest.raises(HTTPException) as err:
        env.execute()
    assert err.value.status_code==409
    env.db.add.assert_not_called()
    env.provider.assert_not_awaited()


def test_request_budget_blocks_before_reservation(monkeypatch):
    env=fixture(monkeypatch)
    monkeypatch.setattr(env.api,"get_cdas_request_budget_status",lambda *args,**kwargs:{"remaining":22})
    with pytest.raises(HTTPException):
        env.execute()
    env.db.add.assert_not_called()
    env.provider.assert_not_awaited()


def test_reservation_committed_before_provider_and_uncertainty_retained(monkeypatch):
    env=fixture(monkeypatch)
    row=SimpleNamespace(id=uuid4(),status="reserved",outcome={})
    monkeypatch.setattr(env.api,"CdasBulkResult", MagicMock(return_value=row))
    env.db.query.return_value.filter.return_value.one.return_value=row
    async def interrupted(*args,**kwargs):
        env.db.commit.assert_called_once()
        raise TimeoutError("synthetic timeout")
    env.provider.side_effect=interrupted
    result=env.execute()
    assert result["status"]=="uncertain"
    assert row.status=="uncertain"
    assert env.db.commit.call_count==2


def test_live_enabled_only_for_allowlisted_company(monkeypatch):
    env=fixture(monkeypatch, environment="live")
    monkeypatch.setattr(env.api.settings, "CDAS_BULK_LIVE_COMPANY_IDS", str(env.context.company_id))
    row=SimpleNamespace(id=uuid4(),status="reserved",outcome={})
    monkeypatch.setattr(env.api,"CdasBulkResult", MagicMock(return_value=row))
    env.provider.return_value={"reference":"synthetic"}
    assert env.execute()["status"]=="completed"
    assert env.provider.call_args.kwargs["_expected_environment"]=="live"
    assert not env.api._bulk_execution_enabled(uuid4(), "live")
