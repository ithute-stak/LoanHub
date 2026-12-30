"""Opt-in existing-link-only LoanHub portal credential exchange.

No environment lookup or default HTTP transport. A reviewed private bootstrap
must supply the exact company, persisted vault, trusted ID-token keys and
approved transport. The review uses synthetic signed tokens and MockTransport
only; this is not a live activation, registration or financial command.
"""
from datetime import datetime, timedelta, timezone
import re
from uuid import UUID

import httpx
import jwt

from backend.app.auth_verification import CentralAccessClaims
from backend.app.borrower_portal import SessionCredential
from backend.app.sessions import ActiveSession
from loanhub.borrower_vault import PersistentBorrowerVault
from loanhub.gateway import API

ISSUER = "https://auth.ithute.co.ls"
AUDIENCE = "batlokoa-customers"


def approved_link_transport():
    """Inert factory for separately approved runtime use, never a network call itself."""
    return httpx.HTTPTransport(verify=True, trust_env=False, retries=0)


def opaque_token(token):
    return isinstance(token, str) and re.fullmatch(r"bp1_[A-Za-z0-9_-]{43}", token) is not None


def _uuid(value):
    return isinstance(value, str) and str(UUID(value)) == value and UUID(value).int != 0


def _json(response, limit):
    if (response.status_code != 200 or len(response.content) > limit
            or response.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"):
        raise ValueError("Portal unavailable")
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("Portal unavailable")
    return data


class ExistingLinkedGrantService:
    """Authenticate a previously linked borrower; never handle activation codes."""

    def __init__(self, *, company, vault, keys, exchange_key, transport_factory):
        if (not isinstance(company, UUID) or not company.int
                or type(vault) is not PersistentBorrowerVault
                or vault._company != company or vault._issuer != ISSUER
                or not callable(getattr(keys, "get_signing_key_from_jwt", None))
                or not isinstance(exchange_key, str) or not 43 <= len(exchange_key) <= 512
                or not exchange_key.isascii() or not all(33 <= ord(ch) <= 126 for ch in exchange_key)
                or not callable(transport_factory)):
            raise ValueError("Existing-link grant configuration required")
        self.company, self.vault, self.keys = company, vault, keys
        self._key, self._transport_factory = exchange_key, transport_factory

    def _client(self):
        transport = self._transport_factory()
        if not isinstance(transport, httpx.BaseTransport):
            raise ValueError("Approved transport required")
        return httpx.Client(transport=transport, trust_env=False,
                            follow_redirects=False, timeout=8)

    def verify(self, session, token):
        """LoanHub's opaque grant context checks the effective account, KYC and grant revocation."""
        try:
            if (not isinstance(session, ActiveSession) or not opaque_token(token)
                    or session.context.tenant_id != str(self.company)
                    or not _uuid(session.context.customer_id)
                    or not _uuid(session.context.auth_subject)
                    or session.expires_at is None or session.expires_at <= datetime.now(timezone.utc)):
                return None
            # The key and ID token are never sent to a read endpoint.
            with self._client() as client:
                data = _json(client.get(API + "/api/v1/borrower-portal/context",
                    headers={"Authorization": "Bearer " + token, "Accept": "application/json",
                             "Cache-Control": "no-store"}), 4096)
            if (data.get("company_id") != str(self.company)
                    or data.get("borrower_id") != session.context.customer_id
                    or not _uuid(data.get("user_id"))):
                return None
            return token
        except Exception:
            return None

    def provision(self, session, claims, identity, nonce):
        """Called only after a one-use OIDC callback has issued a private session.

        Validate the signed ID proof again against the actual exchange contract.
        Match subject AND central SID to the already verified access/session.
        Never accept a browser-supplied grant, account, tenant or endpoint.
        """
        try:
            if (not isinstance(session, ActiveSession) or not isinstance(claims, CentralAccessClaims)
                    or claims.iss != ISSUER or claims.aud != AUDIENCE
                    or claims.sub != session.context.auth_subject
                    or claims.sid != str(session.central_sid)
                    or session.context.tenant_id != str(self.company)
                    or not _uuid(session.context.customer_id)
                    or not _uuid(claims.sub) or not _uuid(claims.sid)
                    or not isinstance(identity, str) or not 32 <= len(identity) <= 8192
                    or not isinstance(nonce, str) or not 1 <= len(nonce) <= 256):
                return False
            proof = jwt.decode(identity, self.keys.get_signing_key_from_jwt(identity).key,
                algorithms=["RS256"], issuer=ISSUER, audience=AUDIENCE,
                options={"require": ["iss", "aud", "iat", "exp", "sub", "sid", "nonce"],
                         "strict_aud": True}, leeway=0)
            if (proof.get("sub") != claims.sub or proof.get("sid") != claims.sid
                    or proof.get("nonce") != nonce or proof.get("token_use") != "id"
                    or proof.get("azp", AUDIENCE) != AUDIENCE
                    or proof.get("phone_number_verified") is not True
                    or not isinstance(proof.get("phone_number"), str)
                    or not re.fullmatch(r"(?:[+]?266)?[0-9]{8}", proof["phone_number"].strip())):
                return False
            deadline = min(datetime.fromtimestamp(proof["exp"], timezone.utc),
                           datetime.fromtimestamp(claims.exp, timezone.utc), session.expires_at)
            if deadline <= datetime.now(timezone.utc) + timedelta(seconds=5):
                return False

            def issue():
                start = datetime.now(timezone.utc)
                # This endpoint issues/revokes authentication grants upstream.
                # The absence of X-Activation is intentional and non-negotiable.
                with self._client() as client:
                    data = _json(client.post(API + "/api/v1/borrower-portal/exchange",
                        headers={"X-Portal-Key": self._key, "X-Identity": identity,
                                 "Accept": "application/json", "Cache-Control": "no-store"}), 2048)
                ttl, token = data.get("expires_in"), data.get("token")
                if (data.get("company_id") != str(self.company)
                        or data.get("borrower_id") != session.context.customer_id
                        or data.get("subject") != claims.sub or data.get("sid") != claims.sid
                        or type(ttl) is not int or not 5 < ttl <= 900 or not opaque_token(token)):
                    return None
                credential = SessionCredential(token, min(deadline, start + timedelta(seconds=ttl)))
                # Revalidate the issued grant against the real read-only context
                # contract, not merely the exchange's successful HTTP status.
                if not credential.current() or self.verify(session, token) != token:
                    return None
                return credential

            return self.vault.provision_linked(session, issue=issue, verify=self.verify)
        except Exception:
            # Never expose provider claims, phone, secrets or response content.
            return False
