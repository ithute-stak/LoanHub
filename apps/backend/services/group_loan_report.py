"""Confidential company loan register; no changes to loan accounting."""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape

from fastapi import HTTPException, Response
from sqlalchemy.orm import joinedload

from core.access_control import require_tenant_roles
from database.models.audit_log import AuditLog
from database.models.borrower import Borrower
from database.models.client_loan_company import ClientCompanyLoan as Loan
from database.models.company_client import CompanyBorrowerAccount
from database.models.enums import LoanStatus, UserRole
from database.models.origination import BorrowerBankAccount
from database.models.user import User
from services.credential_service import decrypt_credential

HEADERS = ("No.", "Full names", "Folio group", "Bank", "Bank account", "Folio",
           "Date borrowed", "Borrowed (M)", "Paid (M)", "Owed (M)")
ROLES = {UserRole.COMPANY_OWNER, UserRole.COMPANY_OWNER_COPY, UserRole.COMPANY_ADMIN}


def report_loans_and_accounts(db, context, start, end):
    # Bulk disclosure is more sensitive than an individual profile reveal.
    if context.is_platform_admin or context.role not in ROLES or not context.company_id:
        raise HTTPException(403, "Company owner or administrator required")
    require_tenant_roles(context, ROLES)
    if end < start or end == date.max or (end-start).days > 366:
        raise HTTPException(400, "Select a valid borrowing period of at most 367 days")
    query = db.query(Loan).options(
        joinedload(Loan.borrower).joinedload(Borrower.user).joinedload(User.person),
    ).filter(
        Loan.company_id == context.company_id,
        Loan.disbursed_at >= datetime.combine(start, time.min),
        Loan.disbursed_at < datetime.combine(end + timedelta(days=1), time.min),
        Loan.status.notin_([LoanStatus.CANCELLED, LoanStatus.REJECTED]),
    )
    loans = query.order_by(Loan.disbursed_at, Loan.id).limit(10001).all()
    if len(loans) > 10000:
        raise HTTPException(400, "Narrow the borrowing period")
    ids = {loan.borrower_id for loan in loans}
    accounts = db.query(BorrowerBankAccount).join(
        CompanyBorrowerAccount,
        (CompanyBorrowerAccount.borrower_id == BorrowerBankAccount.borrower_id)
        & (CompanyBorrowerAccount.company_id == BorrowerBankAccount.company_id),
    ).filter(
        BorrowerBankAccount.company_id == context.company_id,
        BorrowerBankAccount.borrower_id.in_(ids),
    ).order_by(BorrowerBankAccount.salary_account.desc(),
               BorrowerBankAccount.updated_at.desc(), BorrowerBankAccount.id).all()
    selected = {}
    for account in accounts:
        selected.setdefault(account.borrower_id, account)
    return loans, selected


def folio_group(loan):
    return (loan.folio_group_code or "Unassigned").strip()


def report_bank(loan, account):
    return ((account.bank_name if account else loan.borrower.bank_name) or "Not recorded").strip()


def report_options(db, context, start, end):
    loans, selected = report_loans_and_accounts(db, context, start, end)
    def unique(values):
        return sorted({value.casefold(): value for value in values}.values(), key=str.casefold)
    return {
        "groups": unique(folio_group(loan) for loan in loans),
        "banks": unique(report_bank(loan, selected.get(loan.borrower_id)) for loan in loans),
    }


def collect_rows(db, context, start, end, group, bank):
    loans, selected = report_loans_and_accounts(db, context, start, end)
    rows = []
    for loan in loans:
        borrower = loan.borrower
        name = folio_group(loan)
        if group.strip() and group.strip().casefold() != name.casefold():
            continue
        account = selected.get(loan.borrower_id)
        bank_name = report_bank(loan, account)
        if bank.strip() and bank.strip().casefold() != bank_name.casefold():
            continue
        number = decrypt_credential(account.account_number_encrypted) if account else "Unavailable"
        person = borrower.user.person if borrower.user else None
        rows.append([len(rows)+1, person.full_name if person else "Name unavailable",
                     name, bank_name, number or "Unavailable", loan.folio_number,
                     loan.disbursed_at.date().isoformat(), loan.principal_amount,
                     loan.amount_paid, loan.balance])
    return rows


def totals_row(rows):
    return ["TOTAL"] + [""] * 6 + [
        sum((Decimal(row[i]) for row in rows), Decimal("0.00")) for i in (7, 8, 9)
    ]


def render_xlsx(rows, metadata):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    book = Workbook()
    sheet = book.active
    sheet.title = "Group loans"
    for value in metadata:
        sheet.append([value])
        sheet.cell(sheet.max_row, 1).data_type = "s"
    header_index = sheet.max_row + 1
    sheet.append(HEADERS)
    for row in [*rows, totals_row(rows)]:
        sheet.append(row)
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
            elif cell.column >= 8:
                cell.number_format = "#,##0.00"
    for cell in sheet[header_index]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="153A64")
    for cell in sheet[sheet.max_row]:
        cell.font = Font(bold=True)
    for i, width in enumerate([10, 34, 24, 22, 24, 22, 18, 19, 19, 19], 1):
        sheet.column_dimensions[get_column_letter(i)].width = width
    sheet.freeze_panes = f"A{header_index+1}"
    sheet.auto_filter.ref = f"A{header_index}:J{header_index+len(rows)}"
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def render_pdf(db, company, rows, metadata):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import LongTable, Paragraph, TableStyle
    from services.pdf_design_system import DocumentContext, build_document, document_styles
    styles = document_styles()
    cell = ParagraphStyle("GroupLoanCell", fontSize=7, leading=9)
    head = ParagraphStyle("GroupLoanHead", parent=cell, textColor=colors.white, fontName="Helvetica-Bold")
    def paragraph(value, style=cell):
        return Paragraph(escape(f"{value:,.2f}" if isinstance(value, Decimal) else str(value)), style)
    story = [Paragraph(escape(line), styles["body"]) for line in metadata]
    data = [[paragraph(v, head) for v in HEADERS]]
    data += [[paragraph(v) for v in row] for row in [*rows, totals_row(rows)]]
    table = LongTable(data, colWidths=[10*mm, 40*mm, 24*mm, 25*mm, 34*mm,
        27*mm, 22*mm, 24*mm, 24*mm, 24*mm], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0,0), (-1,0), colors.HexColor("#153A64")),
        ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, colors.HexColor("#F1F5FA")]),
        ("VALIGN", (0,0), (-1,-1), "TOP"),
        ("LINEABOVE", (0,-1), (-1,-1), 1, colors.HexColor("#153A64")),
    ]))
    story.append(table)
    return build_document(story=story, context=DocumentContext(db=db, company=company,
        title="Group Loan Report", reference="GROUP-LOANS", confidential=True),
        title="Group Loan Report", pagesize=landscape(A4))


def export_group_report(db, context, start, end, group, bank, format):
    if format not in {"pdf", "xlsx"}:
        raise HTTPException(400, "Select PDF or Excel")
    rows = collect_rows(db, context, start, end, group, bank)
    metadata = ["Group Loan Report", f"Borrowed: {start} to {end}",
                f"Folio group: {group or 'All'} | Bank: {bank or 'All'}",
                f"Generated: {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}",
                "Current recorded principal, cumulative paid and outstanding balance; not historical closing balances.",
                "Current salary/preferred bank account, not necessarily the original disbursement account. Confidential."]
    if format == "pdf":
        content = render_pdf(db, context.company, rows, metadata)
        mime = "application/pdf"
    else:
        content = render_xlsx(rows, metadata)
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    db.add(AuditLog(user_id=context.user.id, company_id=context.company_id,
        action="reports.group_loans_exported", table_name="borrower_bank_accounts",
        entity_type="group_loan_report", description="Confidential loan register exported",
        actor_role=context.role.value, severity="info", status="success",
        event_data={"row_count": len(rows), "format": format, "start": str(start), "end": str(end)}))
    db.commit()
    return Response(content=content, media_type=mime, headers={
        "Content-Disposition": f"attachment; filename=group-loans.{format}",
        "Cache-Control": "no-store, private", "Pragma": "no-cache"})
