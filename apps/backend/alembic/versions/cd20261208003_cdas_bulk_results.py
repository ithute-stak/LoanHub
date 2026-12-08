"""Persist durable bulk CDAS execution reservations."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "cd20261208003"
down_revision = "cd20261208002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "cdas_bulk_results",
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
        sa.Column("consent_id", UUID(as_uuid=True), sa.ForeignKey("cdas_bulk_consents.id"), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("outcome", JSONB(), nullable=False),
        sa.CheckConstraint("status IN ('reserved','completed','failed','uncertain')", name="ck_cdas_bulk_result_status"),
        sa.UniqueConstraint("draft_id", "account_id", name="uq_cdas_bulk_result_client"),
    )
    op.create_index("ix_cdas_bulk_results_company_id", "cdas_bulk_results", ["company_id"])
    scope = ("current_setting('loanhub.actor_scope', true) = 'tenant' "
             "AND current_setting('loanhub.role', true) IN ('company_owner','company_admin') "
             "AND company_id = NULLIF(current_setting('loanhub.company_id', true), '')::uuid "
             "AND (NULLIF(current_setting('loanhub.branch_id', true), '') IS NULL "
             "OR branch_id = NULLIF(current_setting('loanhub.branch_id', true), '')::uuid)")
    op.execute("ALTER TABLE cdas_bulk_results ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY cdas_bulk_result_read ON cdas_bulk_results FOR SELECT USING ({scope})")
    op.execute(f"CREATE POLICY cdas_bulk_result_insert ON cdas_bulk_results FOR INSERT WITH CHECK ({scope} AND status = 'reserved' AND actor_user_id = NULLIF(current_setting('loanhub.user_id', true), '')::uuid)")

    actor = "actor_user_id = NULLIF(current_setting('loanhub.user_id', true), '')::uuid"
    op.execute(f"CREATE POLICY cdas_bulk_result_finish ON cdas_bulk_results FOR UPDATE USING ({scope} AND {actor} AND status = 'reserved') WITH CHECK ({scope} AND {actor} AND status IN ('completed','failed','uncertain'))")


def downgrade():
    op.drop_table("cdas_bulk_results")
