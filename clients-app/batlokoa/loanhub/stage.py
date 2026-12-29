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
    for name in verify():
        if name.startswith(("lib/", "test/", "assets/", "web/")) or name in {
                "analysis_options.yaml", "pubspec.yaml", "Dockerfile.web", "deploy/nginx.conf"}:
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
    for name in ("gateway.py", "budget.py"):
        shutil.copyfile(overlay / name, gateway / "loanhub" / name)
    shutil.copyfile(overlay / "budget_preview.dart", work / "lib/budget_preview.dart")
    shutil.copyfile(overlay / "budget_preview_test.dart", work / "test/budget_preview_test.dart")
    for root, patch in ((work, "registration.patch"), (gateway, "portal.patch")):
        subprocess.run(["git", "apply", "-"], cwd=root, check=True, input=(overlay / patch).read_bytes())


if __name__ == "__main__":
    stage(Path(sys.argv[1]))
