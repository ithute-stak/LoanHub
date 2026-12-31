"""No-egress packaged HTTPS probe; never resolve or contact public DNS.

The logical origin is production-shaped but all sockets connect to the
disposable namespace's literal loopback address and a private port. The
client trusts only its freshly generated review CA, never the system store.
"""
from hashlib import sha256
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import socket
import ssl
import sys
import time

HOST = "batlokoa.co.ls"
ORIGIN = "https://" + HOST
PORT = 8443
SESSION = "__Host-batlokoa_session"
CSRF = "__Host-batlokoa_csrf"
STAFF = "__Host-batlokoa_staff_session"
TRUST = Path("/trust")
HANDOFF = Path("/handoff.json")


def adapted_router(reference):
    """Use the exact reference, changing only CI local transport/ports."""
    # Deliberately fail if the reviewed frontend/API route design changes.
    for marker in ("batlokoa.co.ls {", "reverse_proxy gateway:8000",
                   "reverse_proxy company:8080", "reverse_proxy borrower:8080"):
        if reference.count(marker) != 1:
            raise ValueError("Unexpected routing reference")
    return ("{\n    admin off\n    auto_https off\n    persist_config off\n}\n" +
            reference.replace("batlokoa.co.ls {", "https://batlokoa.co.ls:8443 {\n"
                              "    bind 127.0.0.1\n"
                              "    tls /review/server.crt /review/server.key")
            .replace("reverse_proxy gateway:8000", "reverse_proxy 127.0.0.1:8000")
            .replace("reverse_proxy company:8080", "reverse_proxy 127.0.0.1:8080")
            .replace("reverse_proxy borrower:8080", "reverse_proxy 127.0.0.1:8081"))


def adapted_borrower(reference):
    if reference.count("listen 8080;") != 1:
        raise ValueError("Unexpected borrower listener")
    return reference.replace("listen 8080;", "listen 127.0.0.1:8081;")


def tls_context(ca):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(cafile=str(ca))
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    return context


class LoopbackHTTPS(HTTPConnection):
    """HTTPS over a fixed socket with logical Host and SNI, no resolver."""
    def __init__(self, context, hostname=HOST):
        super().__init__(HOST, 443, timeout=4)
        self.context = context
        self.hostname = hostname

    def connect(self):
        plain = socket.create_connection(("127.0.0.1", PORT), timeout=self.timeout)
        try:
            self.sock = self.context.wrap_socket(plain, server_hostname=self.hostname)
        except BaseException:
            plain.close()
            raise


def read(path, *, method="GET", cookie=None, origin=None, csrf=None, ca=None):
    if not path.startswith("/") or path.startswith("//"):
        raise ValueError("Only fixed relative review paths")
    connection = LoopbackHTTPS(tls_context(ca or TRUST / "ca.pem"))
    headers = {"Host": HOST, "Accept": "*/*"}
    if cookie:
        headers["Cookie"] = cookie
    if origin:
        headers["Origin"] = origin
    if csrf:
        headers["X-CSRF-Token"] = csrf
    try:
        connection.request(method, path, body=b"" if method == "POST" else None, headers=headers)
        response = connection.getresponse()
        body = response.read(16_000_001)
        assert len(body) <= 16_000_000
        return response.status, response.headers, body
    finally:
        connection.close()


def ready():
    for _ in range(25):
        try:
            status, _, body = read("/healthz")
            if status == 200 and json.loads(body) == {"status": "ok"}:
                return
        except (OSError, ValueError):
            pass
        time.sleep(1)
    raise AssertionError("Isolated HTTPS gateway did not become ready")


def tls_denials():
    for ca, hostname in ((TRUST / "wrong-ca.pem", HOST),
                         (TRUST / "ca.pem", "foreign.invalid")):
        connection = LoopbackHTTPS(tls_context(ca), hostname=hostname)
        try:
            connection.connect()
        except ssl.SSLError:
            continue
        finally:
            connection.close()
        raise AssertionError("Unapproved CA or hostname was accepted")


def portals():
    # Both static servers start independently of the gateway. Wait for the
    # explicit two HTTP listeners, never treat a 502 as a passing asset check.
    for _ in range(15):
        if all(read(root)[0] == 200 for root in ("/", "/borrower/")):
            break
        time.sleep(1)
    else:
        raise AssertionError("Packaged static portals did not become ready")
    for root, label, policy in (
        ("/", "COMPANY", "camera=(), microphone=(), geolocation=(self)"),
        ("/borrower/", "BORROWER", "camera=(), microphone=(), geolocation=()"),
    ):
        status, headers, body = read(root)
        assert status == 200 and f'<base href="{root}">'.encode() in body
        assert headers["X-Frame-Options"] == "DENY"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Permissions-Policy"] == policy
        assert "no-store" in headers["Cache-Control"]
        status, _, script = read(root + "main.dart.js")
        assert status == 200 and sha256(script).hexdigest() == os.environ[label + "_SHA"]
        status, _, logo = read(root + "assets/assets/branding/batlokoa_logo.webp")
        assert status == 200 and sha256(logo).hexdigest() == os.environ["LOGO_SHA"]
    status, headers, _ = read("/borrower")
    assert status == 308 and headers["Location"] == "/borrower/"


def status(cookie, expected):
    code, headers, body = read("/api/v1/auth/session", cookie=cookie)
    assert code == 200 and "no-store" in headers["Cache-Control"]
    assert json.loads(body) == {"authenticated": expected}


def guards():
    code, _, body = read("/api/v1/capabilities")
    caps = json.loads(body)
    assert code == 200 and caps["mode"] == "integration_disabled"
    assert caps["capabilities"] and not any(caps["capabilities"].values())
    for path in ("/api/v1/payments/intents", "/api/v1/loans/applications"):
        code, headers, body = read(path, method="POST")
        assert code == 503 and json.loads(body)["code"] == "INTEGRATION_DISABLED"
        assert "no-store" in headers["Cache-Control"]


def cookie_header(saved, *, csrf=None, customer=None):
    return f"{SESSION}={saved['customer'] if customer is None else customer}; {CSRF}={saved['csrf'] if csrf is None else csrf}"


def csrf_denials(saved):
    path = "/api/v1/auth/logout"
    cookie = cookie_header(saved)
    # Try only the known synthetic local logout route; never an upstream
    # registration or financial action. Each denial must preserve the session.
    for origin, proof, cookies, expected in (
        ("https://foreign.invalid", saved["csrf"], cookie, 403),
        (ORIGIN, None, cookie, 403),
        (ORIGIN, "x" * 43, cookie, 403),
        (ORIGIN, "x" * 43, cookie_header(saved, csrf="x" * 43), 401),
    ):
        code, headers, _ = read(path, method="POST", origin=origin, cookie=cookies, csrf=proof)
        assert code == expected and "no-store" in headers["Cache-Control"]
        status(cookie, True)


def logout(saved):
    code, headers, body = read("/api/v1/auth/logout", method="POST", origin=ORIGIN,
                               cookie=cookie_header(saved), csrf=saved["csrf"])
    assert code == 200 and json.loads(body) == {"logged_out": True}
    assert "no-store" in headers["Cache-Control"]
    cleared = SimpleCookie()
    for value in headers.get_all("Set-Cookie", []):
        cleared.load(value)
    assert set(cleared) == {SESSION, CSRF}
    for name in (SESSION, CSRF):
        item = cleared[name]
        assert (item.value == "" and item["path"] == "/" and item["secure"]
                and item["samesite"].lower() == "strict" and item["max-age"] == "0"
                and not item["domain"])
    assert cleared[SESSION]["httponly"] and not cleared[CSRF]["httponly"]
    status(cookie_header(saved), False)


def review(mode):
    assert os.geteuid() == 10001 and {name for _, name in socket.if_nameindex()} == {"lo"}
    assert os.statvfs(TRUST).f_flag & os.ST_RDONLY and os.statvfs(HANDOFF).f_flag & os.ST_RDONLY
    saved = json.loads(HANDOFF.read_bytes())
    cookie = cookie_header(saved)
    if mode == "outage":
        # Caddy remains available while the gateway process is absent.
        code, _, body = read("/api/v1/auth/session", cookie=cookie)
        assert code in (502, 503, 504) and b'"authenticated":true' not in body
        portals()
        print("Gateway outage denied private session read while both packaged portals remained routed")
        return
    ready()
    guards()
    if mode == "initial":
        tls_denials()
        portals()
        status(None, False)
        status(cookie, True)
        # Active staff cookie under the customer cookie name and vice versa;
        # neither route can reach an upstream identity verifier with these.
        status(cookie_header(saved, customer=saved["staff"]), False)
        code, headers, _ = read("/api/v1/staff/session", cookie=f"{STAFF}={saved['customer']}")
        assert code == 401 and "no-store" in headers["Cache-Control"]
        csrf_denials(saved)
        print("Private TLS routed both packaged portals and persistent customer session; cross-portal and CSRF denial passed")
    elif mode == "restart":
        status(cookie, True)
        logout(saved)
        print("Replacement packaged gateway recovered session through HTTPS; valid logout cleared cookies")
    elif mode == "replay":
        status(cookie, False)
        code, headers, _ = read("/api/v1/auth/logout", method="POST", origin=ORIGIN,
                                cookie=cookie, csrf=saved["csrf"])
        assert code == 401 and "no-store" in headers["Cache-Control"]
        print("Second replacement denied revoked cookie replay through unchanged HTTPS router")
    else:
        raise ValueError("Unknown synthetic review phase")


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "render":
        config, borrower, output = map(Path, sys.argv[2:])
        (output / "Caddyfile").write_text(adapted_router(config.read_text()))
        (output / "borrower.conf").write_text(adapted_borrower(borrower.read_text()))
    elif len(sys.argv) == 2 and sys.argv[1] in ("initial", "outage", "restart", "replay"):
        review(sys.argv[1])
    else:
        raise SystemExit("Synthetic review command required")
