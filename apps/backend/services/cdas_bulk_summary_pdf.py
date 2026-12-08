"""Management-only summary of persisted bulk CDAS assessment outcomes."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def build_bulk_summary_pdf(*, draft_reference, environment, generated_at: datetime, items: list[dict]) -> bytes:
    """Never infer successful affordability from incomplete or failed outcomes."""
    if not 1 <= len(items) <= 500 or environment not in {"test", "live"}:
        raise ValueError("Invalid bulk summary scope")
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), leftMargin=15*mm,
                            rightMargin=15*mm, topMargin=15*mm, bottomMargin=15*mm,
                            title="CDAS bulk affordability summary")
    body = ParagraphStyle("body", fontName="Helvetica", fontSize=9, leading=12)
    heading = ParagraphStyle("heading", parent=body, fontSize=17, leading=22)
    header = ParagraphStyle("header", parent=body, textColor=colors.white, fontName="Helvetica-Bold")
    def p(value, style=body):
        return Paragraph(escape(str(value if value is not None else "—")), style)
    story = [p("CDAS bulk affordability summary", heading),
             p(f"Draft: {draft_reference} | Environment: {environment.upper()} | Generated: {generated_at.isoformat()}"),
             p("Confidential management report. Point-in-time provider results; not a loan approval.")]
    rows = [[p(x, header) for x in ("Client reference", "Employee number", "Outcome", "Affordability", "Report reference")]]
    completed = 0
    for item in items:
        status = str(item.get("status", "pending"))
        amount = "—"
        reference = "—"
        if status == "completed":
            try:
                value = Decimal(str(item.get("affordability")))
                if not value.is_finite() or value < 0 or not item.get("reference") or not item.get("file_id"):
                    raise ValueError("Incomplete result")
                amount, reference = f"M {value:,.2f}", item["reference"]
                completed += 1
            except (InvalidOperation, ValueError, TypeError):
                status = "invalid_result"
        rows.append([p(item.get("account_reference")), p(item.get("employee_number")),
                     p(status.replace("_", " ")), p(amount), p(reference)])
    story.extend([Spacer(1, 5*mm), p(f"Completed: {completed} / {len(items)}; incomplete or unsuccessful: {len(items)-completed}"), Spacer(1, 4*mm)])
    table = Table(rows, colWidths=[50*mm, 43*mm, 50*mm, 43*mm, 70*mm], repeatRows=1)
    table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#103554")),
                              ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor("#F2F6FA")]),
                              ("VALIGN",(0,0),(-1,-1),"TOP"),("BOTTOMPADDING",(0,0),(-1,-1),6)]))
    story.append(table)
    doc.build(story)
    return buffer.getvalue()
