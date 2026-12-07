"""Regression checks for the confidential group loan register."""
from datetime import date
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from openpyxl import load_workbook

from database.models.enums import UserRole
from services.group_loan_report import collect_rows, render_xlsx, totals_row


class ForbiddenQuery:
    def query(self, *args, **kwargs):
        raise AssertionError("Rejected requests must not access loan data")


def context(role=UserRole.COMPANY_OWNER, platform=False, staff=True):
    return SimpleNamespace(role=role, is_platform_admin=platform,
                           company_id=uuid4(),
                           staff=SimpleNamespace(role=role) if staff else None)


@pytest.mark.parametrize("ctx", [
    context(UserRole.BRANCH_MANAGER),
    context(platform=True),
    context(staff=False),
])
def test_forbidden_before_query(ctx):
    with pytest.raises(HTTPException) as error:
        collect_rows(ForbiddenQuery(), ctx, date(2026, 1, 1),
                     date(2026, 1, 31), "", "")
    assert error.value.status_code == 403


@pytest.mark.parametrize("start,end", [
    (date(2026, 2, 1), date(2026, 1, 1)),
    (date(2024, 1, 1), date(2026, 1, 1)),
    (date.max, date.max),
])
def test_invalid_period_before_query(start, end):
    with pytest.raises(HTTPException) as error:
        collect_rows(ForbiddenQuery(), context(), start, end, "", "")
    assert error.value.status_code == 400


def test_excel_preserves_account_and_folio_and_neutralizes_formula():
    rows = [
        [1, "=1+1", "Group A", "Bank A", "00001234", "0007",
         "2026-01-01", Decimal("100.20"), Decimal("25.10"), Decimal("75.10")],
        [2, "Second borrower", "Group A", "Bank A", "00001235", "0008",
         "2026-01-31", Decimal("200.30"), Decimal("20.20"), Decimal("180.10")],
    ]
    assert totals_row(rows)[7:] == [Decimal("300.50"), Decimal("45.30"), Decimal("255.20")]
    sheet = load_workbook(BytesIO(render_xlsx(rows, ["Report"]))).active
    assert sheet["B3"].value == "=1+1"
    assert sheet["B3"].data_type == "s"
    assert sheet["E3"].value == "00001234"
    assert sheet["F3"].value == "0007"
    assert sheet["H5"].value == 300.5
    assert sheet["I5"].value == 45.3
    assert sheet["J5"].value == 255.2
    assert sheet.auto_filter.ref == "A2:J4"


def test_empty_report_totals():
    assert totals_row([])[7:] == [Decimal("0.00")] * 3


def test_options_and_exports_use_same_folio_group_and_bank(monkeypatch):
    from services import group_loan_report as report

    borrower = SimpleNamespace(bank_name="Fallback Bank", user=None,
                               employer_name="Different employer")
    loans = [
        SimpleNamespace(borrower=borrower, borrower_id=1, folio_group_code="FORCE",
                        folio_number="ABC-FORCE-00001", disbursed_at=date(2026, 1, 1),
                        principal_amount=Decimal("100"), amount_paid=Decimal("20"),
                        balance=Decimal("80")),
        SimpleNamespace(borrower=borrower, borrower_id=2, folio_group_code="CIVIL"),
    ]
    from datetime import datetime
    loans[0].disbursed_at = datetime(2026, 1, 1)
    account = SimpleNamespace(bank_name="Nedbank", account_number_encrypted="encrypted")
    monkeypatch.setattr(report, "report_loans_and_accounts", lambda *args: (loans, {1: account}))
    def forbidden_decrypt(*args):
        raise AssertionError("Options must never decrypt accounts")
    monkeypatch.setattr(report, "decrypt_credential", forbidden_decrypt)
    args = (None, context(), date(2026, 1, 1), date(2026, 1, 31))
    assert report.report_options(*args) == {"groups": ["CIVIL", "FORCE"],
                                            "banks": ["Fallback Bank", "Nedbank"]}
    monkeypatch.setattr(report, "decrypt_credential", lambda value: "000123")
    rows = report.collect_rows(*args, "force", "nedbank")
    assert len(rows) == 1
    assert rows[0][2:5] == ["FORCE", "Nedbank", "000123"]
    assert report.collect_rows(*args, "Different employer", "") == []
