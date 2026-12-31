"""Disposable synthetic authorization screen for the compiled browser review.

This fixture is copied only into the database review workspace. It is not
an authentication provider or a runtime gateway route. Actual login and
callback handling, secure cookies and persistence belong to the staged app.
"""
import base64
import hashlib
from html import escape
import re
import secrets
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

ISSUER = "https://auth.ithute.co.ls"
CALLBACK = "https://batlokoa.co.ls/api/v1/auth/callback"
CLIENT = "batlokoa-customers"
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
}
VALUE = re.compile(r"[A-Za-z0-9_-]{43}")


class FrontChannelReview:
    """Two synthetic account choices, with one-use fixture authorization codes."""

    def __init__(self):
        self.pending = {}
        self.codes = {}
        self.choices = []
        self.exchanges = []
        self.app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        self.app.add_middleware(TrustedHostMiddleware, allowed_hosts=["auth.ithute.co.ls"])
        self.app.add_api_route("/authorize", self.authorize, methods=["GET"])
        self.app.add_api_route("/choose", self.choose, methods=["GET"])

    @staticmethod
    def denied():
        return JSONResponse({"code": "SYNTHETIC_FIXTURE_DENIED"}, status_code=400, headers=HEADERS)

    @staticmethod
    def cookie_scope_ok(request):
        return not any(name.startswith("__Host-batlokoa_") for name in request.cookies)

    async def authorize(self, request: Request):
        params = request.query_params
        fixed = {"response_type": "code", "client_id": CLIENT, "redirect_uri": CALLBACK,
                 "scope": "openid", "code_challenge_method": "S256"}
        variables = {"state", "nonce", "code_challenge"}
        if (not self.cookie_scope_ok(request)
                or len(params.multi_items()) != len(fixed) + len(variables)
                or set(params) != set(fixed) | variables
                or any(params[key] != value for key, value in fixed.items())
                or any(not VALUE.fullmatch(params[key]) for key in variables)
                or params["state"] in self.pending):
            return self.denied()
        state = params["state"]
        self.pending[state] = (params["nonce"], params["code_challenge"])
        links = []
        for choice, label in (("foreign", "Use foreign synthetic account"),
                              ("linked", "Use linked synthetic account")):
            url = "/choose?" + urlencode({"state": state, "choice": choice})
            links.append(f'<p><a href="{escape(url, quote=True)}">{label}</a></p>')
        return HTMLResponse(
            '<!doctype html><html lang="en"><meta charset="utf-8">'
            '<title>Synthetic identity review</title><main>'
            '<h1>Synthetic identity review</h1>' + "".join(links) + '</main></html>',
            headers=HEADERS)

    async def choose(self, request: Request):
        params = request.query_params
        if (not self.cookie_scope_ok(request)
                or len(params.multi_items()) != 2 or set(params) != {"state", "choice"}
                or params["choice"] not in {"foreign", "linked"}):
            return self.denied()
        transaction = self.pending.pop(params["state"], None)
        if transaction is None:
            return self.denied()
        code = secrets.token_urlsafe(32)
        self.codes[code] = (*transaction, params["choice"])
        self.choices.append(params["choice"])
        # Fixed callback; never accept the browser's choice of destination.
        return RedirectResponse(CALLBACK + "?" + urlencode(
            {"code": code, "state": params["state"]}), status_code=303, headers=HEADERS)

    def consume_exchange(self, fields):
        """Called by the backchannel MockTransport, not by the browser."""
        assert set(fields) == {"grant_type", "client_id", "redirect_uri", "code", "code_verifier"}
        assert all(len(values) == 1 for values in fields.values())
        assert fields["grant_type"] == ["authorization_code"] and fields["client_id"] == [CLIENT]
        assert fields["redirect_uri"] == [CALLBACK]
        transaction = self.codes.pop(fields["code"][0], None)
        assert transaction is not None, "Missing or already consumed synthetic authorization code"
        nonce, challenge, choice = transaction
        computed = base64.urlsafe_b64encode(hashlib.sha256(
            fields["code_verifier"][0].encode("ascii")).digest()).rstrip(b"=").decode()
        assert computed == challenge, "Synthetic PKCE verification failed"
        self.exchanges.append(choice)
        return nonce, challenge, choice
