"""Opt-in, session-bound borrower credential storage using the pinned grant table.

No environment reads, connection creation, migrations, activation endpoints or
automatic provisioning. A trusted operator must supply a verified identity,
approved existing link, private pool/connection factory and separately managed
key ring. This module is only exercised against disposable synthetic sessions.
"""
from datetime import datetime, timedelta, timezone
import json
import re
import secrets
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import psycopg

from backend.app.loanhub_grant_broker import BorrowerAccountEvidence
from backend.app.sessions import ActiveSession
from backend.app.borrower_portal import SessionCredential


class VaultUnavailable(Exception):
    """Private persistence or key failure without database/credential details."""


def _utc(value):
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("Invalid expiry")
    return value.astimezone(timezone.utc)


def _uuid(value):
    result = UUID(str(value))
    if str(result) != str(value) or not result.int:
        raise ValueError("Invalid scope")
    return result


def _token_ok(token):
    return (isinstance(token, str) and 1 <= len(token) <= 8192
            and token.isascii() and all(33 <= ord(ch) <= 126 for ch in token))


class PersistentBorrowerVault:
    """Read-only per-request credential source; explicit provision/revoke only.

    Existing customer_grants rows from another credential format are never
    overwritten or interpreted. Keep key IDs unique across rotations and
    available until the short-lived grants expire. No method is a public route.
    """

    def __init__(self, connect, *, company, issuer, keys, active_key_id,
                 verify_token_for, schema="public"):
        if (not callable(connect) or not callable(verify_token_for)
                or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema)
                or not isinstance(issuer, str) or not issuer.startswith("https://")
                or len(issuer) > 512
                or not keys or active_key_id not in keys or len(keys) > 16
                or any(not isinstance(k, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", k)
                       or not isinstance(v, bytes) or len(v) != 32 for k, v in keys.items())):
            raise ValueError("Invalid borrower vault configuration")
        self._connect = connect
        self._company, self._issuer = _uuid(company), issuer
        self._keys = {name: AESGCM(key) for name, key in keys.items()}
        self._active, self._verify = active_key_id, verify_token_for
        self._links = f'"{schema}".customer_account_links'
        self._sessions = f'"{schema}".customer_sessions'
        self._grants = f'"{schema}".customer_grants'
        self._revocations = f'"{schema}".customer_central_session_revocations'

    def _scope(self, session, *, current=True):
        try:
            if not isinstance(session, ActiveSession):
                return None
            context = session.context
            company, borrower, sid = map(_uuid, (context.tenant_id, context.customer_id, session.central_sid))
            subject = context.auth_subject
            if (company != self._company or not isinstance(subject, str) or
                    not 1 <= len(subject) <= 255 or
                    (current and _utc(session.expires_at) <= datetime.now(timezone.utc))):
                return None
            return self._issuer, subject, company, borrower, sid
        except (ValueError, TypeError, AttributeError):
            return None

    @staticmethod
    def _aad(scope, link, expiry, key_id, version="v1"):
        # Authenticated metadata binds the token to the exact link, central
        # session, tenant, borrower, issuer, subject, deadline and key ID.
        return json.dumps(["batlokoa.borrower.credential." + version, key_id,
                           *map(str, scope), str(link),
                           _utc(expiry).isoformat(timespec="microseconds")],
                          separators=(",", ":"), ensure_ascii=True).encode("ascii")

    def _live_link(self, conn, scope):
        # The approved BFF session and central identity must still be active
        # in this same database. Never infer the mapping from a credential.
        return conn.execute(f"""SELECT l.id,s.expires_at
            FROM {self._links} l JOIN {self._sessions} s ON s.link_id=l.id
            WHERE l.issuer=%s AND l.subject=%s AND l.tenant_id=%s AND l.borrower_id=%s
            AND s.central_sid=%s AND l.revoked_at IS NULL AND s.revoked_at IS NULL
            AND s.expires_at > clock_timestamp()
            AND NOT EXISTS (SELECT 1 FROM {self._revocations} r WHERE r.central_sid=s.central_sid)
            ORDER BY s.expires_at DESC LIMIT 1 FOR SHARE OF l,s""", scope).fetchone()

    def provision(self, session, token):
        """Store a fresh verified LoanHub credential once for this active SID.

        Caller must have independently authenticated the exact BFF session and
        approved the existing identity link. Proof is fetched again; it must
        be fresh, scoped and short-lived. No remote exchange, link creation,
        refresh or automatic retry is performed here.
        """
        scope = self._scope(session)
        if scope is None or not _token_ok(token) or token.startswith("bp1_"):
            return False
        issuer, subject, company, borrower, sid = scope
        try:
            proof = self._verify(token, str(company), str(borrower))
            now = datetime.now(timezone.utc)
            if (not isinstance(proof, BorrowerAccountEvidence) or
                    (proof.tenant_id, proof.borrower_id, proof.role) != (str(company), str(borrower), "borrower")
                    or proof.account_active is not True or proof.session_active is not True
                    or not now - timedelta(seconds=5) <= _utc(proof.verified_at) <= now):
                return False
            expiry = min(now + timedelta(minutes=5), _utc(proof.token_expires_at), _utc(session.expires_at))
            with self._connect() as conn, conn.transaction():
                # Same central-SID lock as the pinned persistent session store.
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (str(sid),))
                live = self._live_link(conn, scope)
                if live is None:
                    return False
                link, db_expiry = live
                expiry = min(expiry, _utc(db_expiry))
                now = datetime.now(timezone.utc)
                if (expiry <= now + timedelta(seconds=2)
                        or _utc(proof.verified_at) < now - timedelta(seconds=5)):
                    return False
                envelope = self._encode(scope, link, expiry, token)
                # No replacement/resurrection. Other grant formats and revoked
                # rows occupy the same unique (link,SID) key; leave them alone.
                return conn.execute(f"""INSERT INTO {self._grants}
                    (link_id,central_sid,encrypted_payload,expires_at)
                    VALUES (%s,%s,%s,%s) ON CONFLICT (link_id,central_sid) DO NOTHING""",
                    (link, sid, envelope, expiry)).rowcount == 1
        except psycopg.Error:
            raise VaultUnavailable("Borrower credential storage unavailable") from None
        except (ValueError, TypeError, AttributeError):
            return False
        except Exception:
            raise VaultUnavailable("Borrower credential verification unavailable") from None

    def _encode(self, scope, link, expiry, token, *, linked=False):
        nonce = secrets.token_bytes(12)
        prefix, version = (b"BFS2:", "v2") if linked else (b"BFS1:", "v1")
        cipher = self._keys[self._active].encrypt(
            nonce, token.encode("ascii"), self._aad(scope, link, expiry, self._active, version))
        return prefix + self._active.encode("ascii") + b":" + nonce + cipher

    def _decode(self, scope, link, raw, expiry):
        raw = bytes(raw)
        if not 36 <= len(raw) <= 8400 or raw[:5] not in (b"BFS1:", b"BFS2:"):
            return None
        version = "v2" if raw.startswith(b"BFS2:") else "v1"
        key_id, encrypted = raw[5:].split(b":", 1)
        name = key_id.decode("ascii")
        key = self._keys.get(name)
        if key is None:
            raise VaultUnavailable("Borrower credential key unavailable")
        token = key.decrypt(encrypted[:12], encrypted[12:],
            self._aad(scope, link, expiry, name, version)).decode("ascii")
        opaque = re.fullmatch(r"bp1_[A-Za-z0-9_-]{43}", token) is not None
        if opaque != (version == "v2"):
            return None
        return token

    def provision_linked(self, session, *, issue, verify):
        """Serialize existing-link-only grant issuance per loan account.

        A fresh, verified OIDC callback is required for every invocation.
        The private exchange adapter validates signed subject, SID, nonce,
        expiry and scope. It may not supply arbitrary browser tokens.
        No activation or re-link is attempted. A revoked or unknown-format
        row is never overwritten. A valid same-SID grant is reused only if
        the upstream account context still authorizes it; a known, expired
        V2 envelope may be renewed with fresh proof.
        """
        scope = self._scope(session)
        if scope is None or not callable(issue) or not callable(verify):
            return False
        _, _, company, borrower, sid = scope
        try:
            with self._connect() as conn, conn.transaction():
                # Serialize exchanges for this borrower across workers: LoanHub
                # revokes the previous account grant when issuing the next one.
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (f"batlokoa:linked:{company}:{borrower}",))
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (str(sid),))
                live = self._live_link(conn, scope)
                if live is None:
                    return False
                link, db_expiry = live
                row = conn.execute(f"""SELECT encrypted_payload,expires_at,revoked_at
                    FROM {self._grants} WHERE link_id=%s AND central_sid=%s FOR UPDATE""",
                    (link, sid)).fetchone()
                if row is not None:
                    raw, previous_expiry, revoked = row
                    if revoked is not None or not bytes(raw).startswith(b"BFS2:"):
                        return False
                    previous = self._decode(scope, link, raw, previous_expiry)
                    if not isinstance(previous, str):
                        return False
                    if _utc(previous_expiry) > datetime.now(timezone.utc):
                        # Never exchange again for a still-current grant. A
                        # remote revocation or service outage denies this login.
                        return (verify(session, previous) == previous
                                and _utc(previous_expiry) > datetime.now(timezone.utc)
                                and self._live_link(conn, scope) is not None)
                # Holding the account/SID locks prevents two overlapping
                # server callbacks from exchanging and revoking each other.
                # No retries if the upstream request outcome is ambiguous.
                credential = issue()
                if (not isinstance(credential, SessionCredential) or not credential.current()
                        or not isinstance(credential.token, str)
                        or not re.fullmatch(r"bp1_[A-Za-z0-9_-]{43}", credential.token)):
                    return False
                # Recheck active link and session after potentially slow IO.
                live = self._live_link(conn, scope)
                if live is None or live[0] != link:
                    return False
                expiry = min(_utc(credential.expires_at), _utc(session.expires_at),
                             _utc(db_expiry), _utc(live[1]))
                if expiry <= datetime.now(timezone.utc) + timedelta(seconds=2):
                    return False
                envelope = self._encode(scope, link, expiry, credential.token, linked=True)
                if row is None:
                    return conn.execute(f"""INSERT INTO {self._grants}
                        (link_id,central_sid,encrypted_payload,expires_at)
                        VALUES (%s,%s,%s,%s) ON CONFLICT (link_id,central_sid) DO NOTHING""",
                        (link, sid, envelope, expiry)).rowcount == 1
                return conn.execute(f"""UPDATE {self._grants} SET encrypted_payload=%s,expires_at=%s
                    WHERE link_id=%s AND central_sid=%s AND revoked_at IS NULL
                    AND expires_at=%s AND expires_at<=clock_timestamp()""",
                    (envelope, expiry, link, sid, previous_expiry)).rowcount == 1
        except psycopg.Error:
            raise VaultUnavailable("Borrower credential storage unavailable") from None
        except (InvalidTag, ValueError, TypeError, AttributeError, UnicodeError):
            return False
        except VaultUnavailable:
            raise
        except Exception:
            raise VaultUnavailable("Borrower credential verification unavailable") from None

    def __call__(self, session):
        """Return the token and authenticated grant expiry for this exact active session."""
        scope = self._scope(session)
        if scope is None:
            return None
        try:
            with self._connect() as conn:
                row = conn.execute(f"""SELECT l.id,g.encrypted_payload,g.expires_at
                    FROM {self._links} l JOIN {self._grants} g ON g.link_id=l.id
                    WHERE l.issuer=%s AND l.subject=%s AND l.tenant_id=%s AND l.borrower_id=%s
                    AND g.central_sid=%s AND l.revoked_at IS NULL AND g.revoked_at IS NULL
                    AND g.expires_at > clock_timestamp()
                    AND EXISTS (SELECT 1 FROM {self._sessions} s WHERE s.link_id=l.id
                        AND s.central_sid=g.central_sid AND s.revoked_at IS NULL
                        AND s.expires_at>clock_timestamp())
                    AND NOT EXISTS (SELECT 1 FROM {self._revocations} r WHERE r.central_sid=g.central_sid)""",
                    scope).fetchone()
            if row is None:
                return None
            link, raw, expiry = row
            if _utc(expiry) <= datetime.now(timezone.utc) or self._scope(session) != scope:
                return None
            token = self._decode(scope, link, raw, expiry)
            return SessionCredential(token, _utc(expiry)) if _token_ok(token) else None
        except psycopg.Error:
            raise VaultUnavailable("Borrower credential storage unavailable") from None
        except (InvalidTag, ValueError, TypeError, UnicodeError):
            return None
        except VaultUnavailable:
            raise
        except Exception:
            raise VaultUnavailable("Borrower credential storage unavailable") from None

    def revoke(self, session):
        """Privileged revocation, without deleting or reusing the grant row."""
        scope = self._scope(session, current=False)
        if scope is None:
            return False
        try:
            with self._connect() as conn, conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (str(scope[-1]),))
                return conn.execute(f"""UPDATE {self._grants} g SET revoked_at=clock_timestamp()
                    FROM {self._links} l WHERE g.link_id=l.id AND l.issuer=%s AND l.subject=%s
                    AND l.tenant_id=%s AND l.borrower_id=%s AND g.central_sid=%s
                    AND g.revoked_at IS NULL""", scope).rowcount == 1
        except psycopg.Error:
            raise VaultUnavailable("Borrower credential storage unavailable") from None
