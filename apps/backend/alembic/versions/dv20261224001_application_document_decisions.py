"""Preserve the exact loan document and actor for each verification or rejection."""
from alembic import op

revision = "dv20261224001"
down_revision = "ld20261224001"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE loan_document_decisions (
            application_id uuid NOT NULL REFERENCES direct_loan_applications(id),
            account_id uuid NOT NULL REFERENCES company_borrower_accounts(id),
            kind varchar(20) NOT NULL CHECK (kind IN ('identity','payslip','bank_statement')),
            file_id uuid NOT NULL REFERENCES managed_files(id),
            checksum varchar(64) NOT NULL,
            attached_by uuid NOT NULL REFERENCES users(id),
            attached_at timestamptz NOT NULL,
            decision varchar(10) NOT NULL CHECK (decision IN ('verified','rejected')),
            reason varchar(1000),
            reviewed_by uuid NOT NULL REFERENCES users(id),
            reviewer_role varchar(60) NOT NULL,
            reviewed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (application_id, kind, file_id),
            CHECK ((decision = 'verified' AND reason IS NULL) OR
                   (decision = 'rejected' AND reason IS NOT NULL AND length(trim(reason)) >= 3))
        )
    """)
    op.execute("""
        CREATE INDEX ix_rejected_loan_document ON loan_document_decisions (account_id, checksum)
        WHERE decision = 'rejected'
    """)


def downgrade():
    op.drop_table("loan_document_decisions")
