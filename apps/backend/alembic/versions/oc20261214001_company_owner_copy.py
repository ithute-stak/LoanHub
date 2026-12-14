"""Add a distinct operational role without changing any existing membership."""
from alembic import op

revision = "oc20261214001"
down_revision = "cd20261208003"
branch_labels = None
depends_on = None


def _operational_policies(roles: str) -> None:
    # Keep the tenant, branch, actor and result-state checks from the original policies.
    tenant = ("current_setting('loanhub.actor_scope', true) = 'tenant' "
              f"AND current_setting('loanhub.role', true) IN ({roles})")
    company = tenant + " AND company_id = NULLIF(current_setting('loanhub.company_id', true), '')::uuid"
    user = "NULLIF(current_setting('loanhub.user_id', true), '')::uuid"
    op.execute(f"""ALTER POLICY loanhub_dc_capture_management_read ON public.loanhub_dc_capture
        USING ({tenant} AND company_id::text = current_setting('loanhub.company_id', true))""")
    op.execute(f"""ALTER POLICY document_issuances_tenant_insert ON document_issuances
        WITH CHECK ({company} AND issued_by_user_id = {user})""")
    op.execute(f"""ALTER POLICY document_issuance_events_tenant_insert ON document_issuance_events
        WITH CHECK ({company} AND actor_user_id = {user} AND EXISTS (
            SELECT 1 FROM document_issuances i WHERE i.id = document_issuance_events.issuance_id
            AND i.company_id = document_issuance_events.company_id))""")
    scope = (company + " AND (NULLIF(current_setting('loanhub.branch_id', true), '') IS NULL "
             "OR branch_id = NULLIF(current_setting('loanhub.branch_id', true), '')::uuid)")
    actor = f"{scope} AND actor_user_id = {user}"
    for name in ("cdas_bulk_draft", "cdas_bulk_consent", "cdas_bulk_result"):
        status = " AND status = 'reserved'" if name == "cdas_bulk_result" else ""
        op.execute(f"ALTER POLICY {name}_read ON {name}s USING ({scope})")
        op.execute(f"ALTER POLICY {name}_insert ON {name}s WITH CHECK ({actor}{status})")
    op.execute(f"""ALTER POLICY cdas_bulk_result_finish ON cdas_bulk_results
        USING ({actor} AND status = 'reserved')
        WITH CHECK ({actor} AND status IN ('completed','failed','uncertain'))""")


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TYPE userrole ADD VALUE IF NOT EXISTS 'COMPANY_OWNER_COPY'")
        _operational_policies("'company_owner', 'company_admin', 'company_owner_copy'")


def downgrade() -> None:
    # PostgreSQL cannot remove one enum label safely. Never promote delegated users.
    if op.get_bind().dialect.name == "postgresql":
        _operational_policies("'company_owner', 'company_admin'")
