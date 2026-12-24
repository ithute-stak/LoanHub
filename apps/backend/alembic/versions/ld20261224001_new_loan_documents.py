"""Record identity reviews and per-application document use."""
from alembic import op

revision = "ld20261224001"
down_revision = "nk20261224001"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE client_identity_reviews (
            account_id uuid NOT NULL REFERENCES company_borrower_accounts(id),
            checksum varchar(64) NOT NULL,
            file_id uuid NOT NULL REFERENCES managed_files(id),
            expires_on date,
            non_expiring boolean NOT NULL,
            reviewed_by uuid NOT NULL REFERENCES users(id),
            reviewed_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (account_id, checksum),
            CHECK (non_expiring = (expires_on IS NULL))
        )
    """)
    op.execute("""
        CREATE TABLE loan_application_documents (
            application_id uuid NOT NULL REFERENCES direct_loan_applications(id),
            account_id uuid NOT NULL REFERENCES company_borrower_accounts(id),
            kind varchar(20) NOT NULL CHECK (kind IN ('identity','payslip','bank_statement')),
            file_id uuid NOT NULL REFERENCES managed_files(id),
            checksum varchar(64) NOT NULL,
            attached_by uuid NOT NULL REFERENCES users(id),
            attached_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (application_id, kind),
            UNIQUE (application_id, checksum)
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_loan_income_document_use
        ON loan_application_documents (account_id, checksum) WHERE kind <> 'identity'
    """)


def downgrade():
    op.drop_table("loan_application_documents")
    op.drop_table("client_identity_reviews")
