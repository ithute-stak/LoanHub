"""Stage only the reviewed original database fixtures, outside the app build."""
from pathlib import Path
import shutil
import sys

from .stage import stage
from .verify_import import ROOT, verify

ORIGINAL_TESTS = (
    "test_sessions_postgres.py",
    "test_oidc_transaction_postgres.py",
    "test_staff_session_store_postgres.py",
    "test_phase38_session_route_postgres.py",
)
MIGRATIONS = (
    "001_customer_account_links.sql",
    "002_customer_sessions.sql",
    "003_oidc_login_transactions.sql",
    "004_customer_grants.sql",
)


def prepare(work):
    paths = verify()
    stage(work)
    gateway = work / "gateway"
    for name in (
        *("backend/tests/" + name for name in ORIGINAL_TESTS),
        *("backend/migrations/" + name for name in MIGRATIONS),
    ):
        if name not in paths:
            raise ValueError("Database review fixture missing from pinned source")
        dest = gateway / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)
    shutil.copyfile(ROOT / "loanhub/persistent_review_test.py", gateway / "test_persistent_review.py")
    shutil.copyfile(ROOT / "loanhub/oidc_frontchannel_review.py", gateway / "oidc_frontchannel_review.py")
    shutil.copyfile(ROOT / "loanhub/test_oidc_frontchannel_review.py", gateway / "test_oidc_frontchannel_review.py")
    shutil.copyfile(ROOT / "loanhub/driver_tls_review.py", gateway / "test_driver_tls_review.py")
    shutil.copyfile(ROOT / "loanhub/tls_review_material.py", gateway / "tls_review_material.py")
    shutil.copyfile(ROOT / "loanhub/linked_grant_contract_review.py", gateway / "loanhub/linked_grant_contract_review.py")
    shutil.copyfile(ROOT / "loanhub/registration_contract_review.py", gateway / "loanhub/registration_contract_review.py")
    shutil.copyfile(ROOT / "loanhub/staff_flow.py", gateway / "loanhub/staff_flow.py")
    shutil.copyfile(ROOT / "loanhub/staff_lending_fixture.py", gateway / "loanhub/staff_lending_fixture.py")


if __name__ == "__main__":
    prepare(Path(sys.argv[1]))
