"""Offline checks for the two separately built Batlokoa web entry points."""
from hashlib import file_digest
from html.parser import HTMLParser
from pathlib import Path
import sys
from urllib.parse import urljoin

from .gateway import PUBLIC
from .verify_import import ROOT

BASES = {"company": "/", "borrower": "/borrower/"}
LOGO = Path("assets/branding/batlokoa_logo.webp")
DESCRIPTIONS = {
    "company": "Batlokoa Financial Services employee sign-in and company operations.",
    "borrower": "Batlokoa Financial Services borrower sign-in, loan balances and repayment schedules.",
}


class Entry(HTMLParser):
    def __init__(self):
        super().__init__()
        self.bases = []
        self.scripts = []
        self.descriptions = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "base":
            self.bases.append(values.get("href"))
        if tag == "script":
            self.scripts.append(values.get("src"))
        if tag == "meta" and values.get("name") == "description":
            self.descriptions.append(values.get("content"))


def check_entry(html, app):
    entry = Entry()
    entry.feed(html)
    entry.close()
    base = BASES[app]
    if entry.bases != [base] or entry.descriptions != [DESCRIPTIONS[app]]:
        raise ValueError(f"Incorrect {app} web entry point")
    if len(entry.scripts) != 1 or not entry.scripts[0] or (
        urljoin(PUBLIC + base, entry.scripts[0]) != PUBLIC + base + "flutter_bootstrap.js"
    ):
        raise ValueError(f"Incorrect {app} bootstrap path")


def portal_page(template, app):
    # The pinned web runner has a literal base and a demo wallet description.
    original = "Batlokoa Finance — your loans, wallet and payments in one place."
    if template.count('<base href="/">') != 1 or template.count(original) != 1:
        raise ValueError("Unexpected upstream web template")
    html = template.replace('<base href="/">', f'<base href="{BASES[app]}">')
    html = html.replace(original, DESCRIPTIONS[app])
    check_entry(html, app)
    return html


def verify_bundles(build):
    scripts = set()
    for app in BASES:
        folder = build / app
        if folder.is_symlink() or not folder.is_dir() or any(p.is_symlink() for p in folder.rglob("*")):
            raise ValueError(f"Missing or linked {app} bundle")
        for name in ("index.html", "flutter_bootstrap.js", "main.dart.js", Path("assets") / LOGO):
            path = folder / name
            if not path.is_file() or not path.stat().st_size:
                raise ValueError(f"Missing or empty {app} file {name}")
        check_entry((folder / "index.html").read_text(encoding="utf-8"), app)
        if (folder / "assets" / LOGO).read_bytes() != (ROOT / LOGO).read_bytes():
            raise ValueError(f"Unexpected {app} branding asset")
        with (folder / "main.dart.js").open("rb") as script:
            scripts.add(file_digest(script, "sha256").digest())
    if len(scripts) != len(BASES):
        raise ValueError("Staff and borrower bundles must be distinct")


if __name__ == "__main__":
    verify_bundles(Path(sys.argv[1]))
