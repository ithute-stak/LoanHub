"""Allow terminal release of rehearsal capacity without deleting identities."""
from alembic import op
import sqlalchemy as sa

revision = "iv20261204002"
down_revision = "iv20261204001"
branch_labels = None
depends_on = None
TABLE = "iveri_allocation_reservations"


def upgrade():
    op.add_column(TABLE, sa.Column("expires_at",sa.DateTime(timezone=True),nullable=True))
    op.add_column(TABLE, sa.Column("released_at",sa.DateTime(timezone=True),nullable=True))
    op.drop_constraint("ck_iveri_allocation_blocked",TABLE,type_="check")
    op.create_check_constraint("ck_iveri_allocation_state",TABLE,"state IN ('blocked','cancelled','expired')")
    op.create_check_constraint("ck_iveri_allocation_release",TABLE,
        "(state = 'blocked' AND released_at IS NULL) OR (state = 'cancelled' AND released_at IS NOT NULL) OR (state = 'expired' AND expires_at IS NOT NULL AND released_at >= expires_at AND released_at IS NOT NULL)")


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM iveri_allocation_reservations WHERE state <> 'blocked' OR expires_at IS NOT NULL OR released_at IS NOT NULL")):
        raise RuntimeError("Refusing to erase reservation lifecycle history")
    op.drop_constraint("ck_iveri_allocation_release",TABLE,type_="check")
    op.drop_constraint("ck_iveri_allocation_state",TABLE,type_="check")
    op.create_check_constraint("ck_iveri_allocation_blocked",TABLE,"state = 'blocked'")
    op.drop_column(TABLE,"released_at")
    op.drop_column(TABLE,"expires_at")
