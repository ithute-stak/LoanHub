"""Store an optional next-of-kin contact on each company client account."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "nk20261224001"
down_revision = "oc20261214001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("company_borrower_accounts", sa.Column("next_of_kin", postgresql.JSONB(), nullable=True))


def downgrade():
    op.drop_column("company_borrower_accounts", "next_of_kin")
