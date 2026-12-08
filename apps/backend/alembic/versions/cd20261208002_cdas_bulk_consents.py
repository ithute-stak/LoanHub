"""Persist immutable bulk CDAS consent events."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "cd20261208002"
down_revision = "cd20261208001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "cdas_bulk_consents",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", sa.String(36)),
        sa.Column("updated_by", sa.String(36)),
        sa.Column("company_id", UUID(as_uuid=True), sa.ForeignKey("loan_companies.id"), nullable=False),
        sa.Column("branch_id", UUID(as_uuid=True), sa.ForeignKey("company_branches.id")),
        sa.Column("actor_user_id", UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("draft_id", UUID(as_uuid=True), sa.ForeignKey("cdas_bulk_drafts.id"), nullable=False),
        sa.Column("account_id", UUID(as_uuid=True), sa.ForeignKey("company_borrower_accounts.id"), nullable=False),
        sa.Column("evidence", JSONB(), nullable=False),
    )
    op.create_index("ix_cdas_bulk_consents_company_id", "cdas_bulk_consents", ["company_id"])
    scope = ("current_setting('loanhub.actor_scope', true) = 'tenant' "
             "AND current_setting('loanhub.role', true) IN ('company_owner','company_admin') "
             "AND company_id = NULLIF(current_setting('loanhub.company_id', true), '')::uuid "
             "AND (NULLIF(current_setting('loanhub.branch_id', true), '') IS NULL "
             "OR branch_id = NULLIF(current_setting('loanhub.branch_id', true), '')::uuid)")
    op.execute("ALTER TABLE cdas_bulk_consents ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY cdas_bulk_consent_read ON cdas_bulk_consents FOR SELECT USING ({scope})")
    op.execute(f"CREATE POLICY cdas_bulk_consent_insert ON cdas_bulk_consents FOR INSERT WITH CHECK ({scope} AND actor_user_id = NULLIF(current_setting('loanhub.user_id', true), '')::uuid)")


def downgrade():
    op.drop_table("cdas_bulk_consents")
