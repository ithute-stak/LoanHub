"""Test only the disposable provider contract; no sockets or real identity."""
import base64
import hashlib
import secrets
import unittest
from urllib.parse import parse_qs, urlsplit

import httpx

from oidc_frontchannel_review import CALLBACK, CLIENT, ISSUER, FrontChannelReview


class FrontChannelReviewTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture = FrontChannelReview()
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.fixture.app), base_url=ISSUER,
            follow_redirects=False))
        self.verifier = secrets.token_urlsafe(48)
        self.params = dict(response_type="code", client_id=CLIENT,
            redirect_uri=CALLBACK, scope="openid", state=secrets.token_urlsafe(32),
            nonce=secrets.token_urlsafe(32), code_challenge_method="S256",
            code_challenge=base64.urlsafe_b64encode(hashlib.sha256(
                self.verifier.encode()).digest()).rstrip(b"=").decode())

    async def test_two_choices_are_fixed_single_use_and_not_token_delivery(self):
        page = await self.client.get("/authorize", params=self.params)
        self.assertEqual(page.status_code, 200)
        self.assertIn("Use linked synthetic account", page.text)
        self.assertIn("Use foreign synthetic account", page.text)
        self.assertEqual(page.headers["cache-control"], "no-store")
        self.assertEqual(page.headers["referrer-policy"], "no-referrer")
        response = await self.client.get("/choose", params={
            "state": self.params["state"], "choice": "linked"})
        self.assertEqual(response.status_code, 303)
        redirect = urlsplit(response.headers["location"])
        self.assertEqual(f"{redirect.scheme}://{redirect.netloc}{redirect.path}", CALLBACK)
        query = parse_qs(redirect.query)
        self.assertEqual(set(query), {"state", "code"})
        self.assertEqual(query["state"], [self.params["state"]])
        self.assertEqual((await self.client.get("/choose", params={
            "state": self.params["state"], "choice": "linked"})).status_code, 400)
        fields = dict(grant_type=["authorization_code"], client_id=[CLIENT],
            redirect_uri=[CALLBACK], code=query["code"], code_verifier=[self.verifier])
        self.assertEqual(self.fixture.consume_exchange(fields),
            (self.params["nonce"], self.params["code_challenge"], "linked"))
        with self.assertRaises(AssertionError):
            self.fixture.consume_exchange(fields)
        self.assertEqual((await self.client.post("/token")).status_code, 404)
        self.assertEqual(self.fixture.exchanges, ["linked"])

    async def test_wrong_destination_and_cookie_leak_are_denied(self):
        invalid = dict(self.params, redirect_uri="https://other.invalid/callback")
        self.assertEqual((await self.client.get("/authorize", params=invalid)).status_code, 400)
        response = await self.client.get("/authorize", params=self.params,
            headers={"cookie": "__Host-batlokoa_session=synthetic"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.fixture.pending)

    async def test_foreign_choice_requires_its_original_pkce_proof(self):
        self.assertEqual((await self.client.get("/authorize", params=self.params)).status_code, 200)
        response = await self.client.get("/choose", params={
            "state": self.params["state"], "choice": "foreign"})
        query = parse_qs(urlsplit(response.headers["location"]).query)
        fields = dict(grant_type=["authorization_code"], client_id=[CLIENT],
            redirect_uri=[CALLBACK], code=query["code"], code_verifier=[secrets.token_urlsafe(48)])
        with self.assertRaises(AssertionError):
            self.fixture.consume_exchange(fields)
        fields["code_verifier"] = [self.verifier]
        with self.assertRaises(AssertionError):
            self.fixture.consume_exchange(fields)
        self.assertEqual(self.fixture.choices, ["foreign"])
        self.assertFalse(self.fixture.exchanges)
