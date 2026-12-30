"""Prepare a disposable build directory without importing local or untracked files."""
from pathlib import Path
import shutil
import subprocess
import sys

from .verify_import import ROOT, verify
from .web_build import portal_page


def stage(work):
    if not work.is_dir() or any(work.iterdir()):
        raise ValueError("An empty build directory is required")
    gateway = work / "gateway"
    # The upstream attendance template permits same-origin location access
    # on explicit staff actions. Keep the borrower template restrictive.
    web_configs = {"deploy/nginx.attendance-staging.conf": "company.conf",
                   "deploy/nginx.conf": "borrower.conf"}
    for name in verify():
        if name in web_configs:
            dest = work / "review-nginx" / web_configs[name]
        elif name.startswith(("lib/", "test/", "assets/", "web/")) or name in {
                "analysis_options.yaml", "pubspec.yaml", "Dockerfile.web"}:
            dest = work / name
        elif name.startswith("backend/app/") or name == "backend/requirements.txt":
            dest = gateway / name
        else:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)
    index = work / "web/index.html"
    template = index.read_text(encoding="utf-8")
    index.write_text(portal_page(template, "company"), encoding="utf-8")
    (work / "borrower-index.html").write_text(portal_page(template, "borrower"), encoding="utf-8")
    overlay = ROOT / "loanhub"
    (gateway / "loanhub").mkdir()
    for name in ("gateway.py", "budget.py", "borrower_vault.py", "linked_grant.py"):
        shutil.copyfile(overlay / name, gateway / "loanhub" / name)
    for name in ("budget_preview.dart", "government_payroll_review.dart", "payroll_document.dart",
                 "payroll_file_picker.dart", "payroll_file_picker_stub.dart", "payroll_file_picker_web.dart"):
        shutil.copyfile(overlay / name, work / "lib" / name)
    for name in ("budget_preview_test.dart", "government_payroll_review_test.dart", "payroll_picker_browser.dart"):
        shutil.copyfile(overlay / name, work / "test" / name)
    for root, patch in ((work, "registration.patch"), (gateway, "portal.patch")):
        subprocess.run(["git", "apply", "-"], cwd=root, check=True, input=(overlay / patch).read_bytes())


if __name__ == "__main__":
    stage(Path(sys.argv[1]))
