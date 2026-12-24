"""Only the submitted documents may appear in the manager's decision screen."""
from types import SimpleNamespace as NS
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response

from database.models.enums import UserRole
from routers import professional_lending as router
from services.new_loan_documents import _matches_attachment


@pytest.fixture
def case(monkeypatch):
    branch = uuid4()
    ctx = NS(company_id=uuid4(), branch_id=branch, is_platform_admin=False,
             staff=NS(role=UserRole.BRANCH_MANAGER))
    app = NS(id=uuid4(), borrower_id=uuid4(), company_id=ctx.company_id, branch_id=branch)
    link = NS(file_id=uuid4(), account_id=uuid4(), branch_id=branch, kind="payslip",
              attached_at=None, expires_on=None, non_expiring=None, checksum="original")
    file = NS(id=link.file_id, branch_id=branch, checksum_sha256=link.checksum,
              category="borrower_payslip", linked_entity_type="company_borrower_account",
              linked_entity_id=str(link.account_id), original_name="example.pdf", mime_type="application/pdf")
    db = MagicMock()
    query = db.query.return_value.filter.return_value
    query.first.return_value = app
    query.all.return_value = [file]
    db.execute.return_value.mappings.return_value.all.return_value = [link]
    read = MagicMock(return_value=b"%PDF-example")
    monkeypatch.setattr(router, "read_file_bytes", read)
    return app, link, file, ctx, db, read


def test_manager_gets_only_submitted_id_and_no_cache(case):
    app, link, file, ctx, db, read = case
    response = Response()
    files = router.list_approval_documents(app.id, response, db, ctx)
    assert "no-store" in response.headers["Cache-Control"]
    assert files[0]["file_id"] == link.file_id
    assert db.execute.call_args.args[1] == dict(application=app.id, borrower=app.borrower_id, company=ctx.company_id)
    read.assert_not_called()
    preview = router.preview_approval_document(app.id, file.id, db, ctx)
    assert preview.body == b"%PDF-example" and preview.media_type == "application/pdf"
    assert "no-store" in preview.headers["Cache-Control"]
    read.assert_called_once_with(file)
    db.commit.assert_not_called()


@pytest.mark.parametrize("reason", ["unattached", "checksum", "account", "category", "removed", "legacy"])
def test_no_profile_fallback(case, reason):
    app, link, file, ctx, db, read = case
    target = file.id
    if reason == "unattached":
        target = uuid4()
    elif reason == "checksum":
        file.checksum_sha256 = "changed"
    elif reason == "account":
        file.linked_entity_id = str(uuid4())
    elif reason == "category":
        file.category = "borrower_bank_statement"
    elif reason == "removed":
        db.query.return_value.filter.return_value.all.return_value = []
    else:
        db.execute.return_value.mappings.return_value.all.return_value = []
        assert router.list_approval_documents(app.id, Response(), db, ctx) == []
    with pytest.raises(HTTPException) as exc:
        router.preview_approval_document(app.id, target, db, ctx)
    assert exc.value.status_code == 404
    read.assert_not_called()


@pytest.mark.parametrize("reason", ["role", "application", "account", "file"])
def test_manager_permissions_rechecked_for_preview(case, reason):
    app, link, file, ctx, db, read = case
    if reason == "role":
        ctx.staff.role = UserRole.LOAN_OFFICER
    else:
        {"application": app, "account": link, "file": file}[reason].branch_id = uuid4()
    with pytest.raises(HTTPException) as exc:
        router.preview_approval_document(app.id, file.id, db, ctx)
    assert exc.value.status_code == 403
    read.assert_not_called()


def test_reviewed_identity_must_belong_to_same_borrower(case):
    app, link, file, *_ = case
    link.kind = "identity"
    for category in ("borrower_national_id", "borrower_passport"):
        file.category = category
        assert _matches_attachment(file, link, app.borrower_id)
    file.linked_entity_type = "borrower_evaluation"
    file.category = "borrower_identity"
    file.linked_entity_id = str(app.borrower_id)
    assert _matches_attachment(file, link, app.borrower_id)
    assert not _matches_attachment(file, link, uuid4())
