"""Test only the isolated CI router's HTTP behavior, never resolve public DNS."""
import hashlib
import json
import os
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

EXPECTED_HOST = "batlokoa.co.ls"
ROUTER = "http://router"
# Redirects are checked, not followed to any external address.
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


opener = build_opener(ProxyHandler({}), NoRedirect())


def read(path, *, method="GET", data=None):
    assert path.startswith("/") and not path.startswith("//")
    request = Request(ROUTER + path, method=method, data=data,
                      headers={"Host": EXPECTED_HOST, "Accept": "*/*",
                               "Content-Type": "application/json"})
    try:
        result = opener.open(request, timeout=4)
    except HTTPError as exc:
        result = exc
    with result:
        body = result.read(16_000_001)
        assert len(body) <= 16_000_000
        return result.status, result.headers, body


def ready():
    for _ in range(35):
        try:
            status, _, body = read("/healthz")
            if status == 200 and json.loads(body) == {"status": "ok"}:
                return
        except (OSError, ValueError, URLError):
            time.sleep(1)
        else:
            time.sleep(1)
    raise AssertionError("Private gateway did not become ready")


def portals():
    for root, label, expected in (
        ("/", "company", "camera=(), microphone=(), geolocation=(self)"),
        ("/borrower/", "borrower", "camera=(), microphone=(), geolocation=()"),
    ):
        status, headers, html = read(root)
        assert status == 200
        assert f'<base href="{root}">'.encode() in html, f"Wrong {label} base"
        assert headers["X-Frame-Options"] == "DENY"
        assert headers["Permissions-Policy"] == expected
        assert "no-store" in headers["Cache-Control"]
        status, headers, script = read(root + "main.dart.js")
        assert status == 200
        assert hashlib.sha256(script).hexdigest() == os.environ[label.upper() + "_SHA"]
        status, _, bootstrap = read(root + "flutter_bootstrap.js")
        assert status == 200 and b"flutter" in bootstrap.lower()
        status, _, logo = read(root + "assets/assets/branding/batlokoa_logo.webp")
        assert status == 200 and hashlib.sha256(logo).hexdigest() == os.environ["LOGO_SHA"]


if sys.argv[1] == "rollback-check":
    # In the deliberate bad-routing rehearsal, the borrower entry must be
    # rejected by the same base validation used in normal verification.
    status, _, body = read("/borrower/")
    assert status == 200 and b'<base href="/">' in body and b'<base href="/borrower/">' not in body
    print("Deliberate incorrect borrower upstream detected")
else:
    ready()
    status, headers, _ = read("/borrower")
    assert status == 308 and headers["Location"] == "/borrower/"
    portals()
    status, _, body = read("/api/v1/capabilities")
    assert status == 200
    caps = json.loads(body)
    assert caps["mode"] == "integration_disabled" and caps["capabilities"]
    assert not any(caps["capabilities"].values())
    for path in ("/api/v1/auth/session", "/api/v1/staff/session", "/api/v1/me/portal"):
        status, headers, _ = read(path)
        assert status == 503 and "no-store" in headers["Cache-Control"]
    # Check only the unconditionally disabled synthetic payment/application
    # endpoints. No authenticated registration command or money movement is sent.
    for path in ("/api/v1/payments/intents", "/api/v1/loans/applications"):
        status, _, body = read(path, method="POST", data=b"{}")
        assert status == 503 and json.loads(body)["code"] == "INTEGRATION_DISABLED"
    print("Verified both compiled portals, private API routes, disabled finance capabilities and safe headers")
