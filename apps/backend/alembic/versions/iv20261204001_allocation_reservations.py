"""Blocked card allocation reservations, no loan balance changes."""
from alembic import op
import sqlalchemy as sa

revision = "iv20261204001"
down_revision = "bc20261124001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("iveri_allocation_reservations",
        sa.Column("id",sa.Uuid(),primary_key=True),
        *(sa.Column(k,sa.Uuid(),nullable=False) for k in ("company_id","loan_id","draft_id")),
        sa.Column("reference",sa.String(64),nullable=False),
        sa.Column("fingerprint",sa.String(64),nullable=False),
        sa.Column("amount_minor",sa.BigInteger(),nullable=False),
        sa.Column("observed_balance_minor",sa.BigInteger(),nullable=False),
        sa.Column("state",sa.String(16),nullable=False),
        sa.Column("created_at",sa.DateTime(),nullable=False,server_default=sa.func.now()),
        sa.Column("updated_at",sa.DateTime(),nullable=False,server_default=sa.func.now()),
        sa.Column("created_by",sa.String(36),nullable=True),
        sa.Column("updated_by",sa.String(36),nullable=True),
        sa.ForeignKeyConstraint(["loan_id","company_id"],["client_company_loan.id","client_company_loan.company_id"],ondelete="RESTRICT",name="fk_iveri_allocation_loan_company"),
        sa.UniqueConstraint("draft_id",name="uq_iveri_allocation_draft"),
        sa.UniqueConstraint("company_id","reference",name="uq_iveri_allocation_reference"),
        sa.CheckConstraint("amount_minor > 0 AND observed_balance_minor >= amount_minor",name="ck_iveri_allocation_amount"),
        sa.CheckConstraint("state = 'blocked'",name="ck_iveri_allocation_blocked"))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM iveri_allocation_reservations")):
        raise RuntimeError("Refusing to erase allocation history")
    op.drop_table("iveri_allocation_reservations")
