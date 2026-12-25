from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from services import loan_document_notifications as alerts
from services import application_document_review as review


@pytest.fixture
def case():
    db = MagicMock(info={})
    query = db.query.return_value
    query.join.return_value = query.filter.return_value = query

    def defaults():
        row = db.add.call_args.args[0]
        row.id = uuid4()
        row.created_at = row.updated_at = datetime.now(timezone.utc)
        row.is_read = row.is_archived = False

    db.flush.side_effect = defaults
    app = NS(id=uuid4(), company_id=uuid4(), branch_id=uuid4(), captured_by_user_id=uuid4(),
             application_reference="TEST-123", channel="branch_walk_in",
             application_type="new_loan", loan_id=None, status="submitted")
    link = NS(kind="payslip", file_id=uuid4(), account_id=uuid4(), branch_id=app.branch_id,
              original_attached_by=uuid4(), attached_by=uuid4(), reviewed_by=uuid4(),
              decision="rejected")
    return db, app, link


@pytest.mark.parametrize("channel", ["credit_origination", "branch_walk_in"])
def test_private_revision_alerts(case, channel):
    db, app, link = case
    app.channel = channel
    submitter = link.original_attached_by if channel == "credit_origination" else app.captured_by_user_id
    alerts.notify_rejection(db, app, link, link.reviewed_by, "Missing page 2")
    uploader = uuid4()
    alerts.notify_correction(db, app, link, uploader, uuid4())
    rejection, correction = db.info["loanhub_realtime_payloads"]
    assert rejection["user_id"] == str(submitter)
    assert "Missing page 2" in rejection["message"]
    assert correction["user_id"] == str(link.reviewed_by)
    assert correction["actor_user_id"] == str(uploader)
    assert "Missing page 2" not in str(correction)
    for payload in (rejection, correction):
        assert payload["type"] == "NOTIFICATION_CREATED"
        assert payload["action_url"] == f"/company/marketplace?workspace=applications&application={app.id}"
        assert "TEST-123" in payload["message"] and "Payslip" in payload["message"]
        assert str(link.file_id) not in str(payload)
    db.commit.assert_not_called()


def test_ineligible_recipients_are_skipped(case):
    db, app, link = case
    db.query.return_value.first.return_value = None
    alerts.notify_rejection(db, app, link, link.reviewed_by, "Missing page 2")
    alerts.notify_correction(db, app, link, uuid4(), uuid4())
    db.add.assert_not_called()
    assert not db.info


@pytest.mark.parametrize("state", ["missing", "rejected", "failed"])
def test_only_successful_replacement_notifies(case, monkeypatch, state):
    import asyncio
    from unittest.mock import AsyncMock

    db, app, link = case
    db.flush.side_effect = None
    ctx = NS(user=NS(id=uuid4()), company_id=app.company_id)
    app.borrower_id = uuid4()
    record = NS(id=uuid4())
    monkeypatch.setattr(review, "check_document", AsyncMock())
    monkeypatch.setattr(review, "save_upload", AsyncMock(return_value=record))
    monkeypatch.setattr(review, "_account", lambda *a, **kw: NS(id=link.account_id, branch_id=app.branch_id))
    docs = [] if state == "missing" else [(link, None)]
    monkeypatch.setattr(review, "approval_documents", lambda *a, **kw: docs)
    monkeypatch.setattr(review, "_attach", MagicMock(side_effect=ValueError if state == "failed" else None))
    notify = MagicMock()
    monkeypatch.setattr(review, "notify_correction", notify)
    upload = review.supply_document(db, app, ctx, link.kind, NS(), link.file_id if docs else None,
                                    "", None, False)
    if state == "failed":
        with pytest.raises(ValueError):
            asyncio.run(upload)
        db.rollback.assert_called_once()
    else:
        asyncio.run(upload)
    if state == "rejected":
        notify.assert_called_once_with(db, app, link, ctx.user.id, record.id)
    else:
        notify.assert_not_called()
