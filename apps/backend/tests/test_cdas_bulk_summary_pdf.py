from datetime import datetime, timezone

import pytest

from services.cdas_bulk_summary_pdf import build_bulk_summary_pdf


def test_bulk_summary_renders_completed_and_pending():
    pdf = build_bulk_summary_pdf(draft_reference="draft-1", environment="test",
        generated_at=datetime.now(timezone.utc), items=[
            {"account_reference":"A1","employee_number":"E1","status":"completed",
             "affordability":"125.50","file_id":"f1","reference":"report-1"},
            {"account_reference":"A2","employee_number":"E2","status":"pending"},
            {"account_reference":"A3","employee_number":"E3","status":"completed",
             "affordability":"NaN","file_id":"f3","reference":"r3"},
        ])
    assert pdf.startswith(b"%PDF-") and len(pdf)>1000


def test_empty_summary_rejected():
    with pytest.raises(ValueError):
        build_bulk_summary_pdf(draft_reference="draft-1", environment="test",
            generated_at=datetime.now(timezone.utc), items=[])
