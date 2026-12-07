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
