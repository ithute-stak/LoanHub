"""Synthetic read-only LoanHub fixture for the staged staff lending workflow.

Only the isolated ASGI/browser review imports this file. It is not copied into
the deployable gateway. Every provider request is explicitly checked; no
real documents, credentials, financial calls or customer data.
"""
import secrets
from threading import Event, Lock
import time
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
import jwt

from loanhub.gateway import API


FIRST_REF = "SYNTHETIC-LENDING-ONE"
SECOND_REF = "SYNTHETIC-LENDING-TWO"
FIRST_NAME = "Synthetic Lending One"
SECOND_NAME = "Synthetic Lending Two"
LOAN_REF = "SYNTHETIC-LOAN-READ"
DOCUMENT_REF = "SYNTHETIC-DOC-METADATA"
FOREIGN_MARKER = "FOREIGN-SYNTHETIC-NEVER-DISPLAY"
PRIVATE_MARKER = "SYNTHETIC-PROVIDER-ONLY"
DESK = "/api/v1/staff/lending/"


class LendingWorkflowFixture:
    def __init__(self, *, delayed=False):
        self.company, self.foreign_company, self.branch, self.other_branch = (uuid4() for _ in range(4))
        self.user, self.foreign_user, self.account, self.second_account = (uuid4() for _ in range(4))
        self.borrower, self.second_borrower, self.loan_id, self.document_id = (uuid4() for _ in range(4))
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.token, self.foreign_token = (self._token(uid) for uid in (self.user, self.foreign_user))
        self.role = "loan_officer"
        self.clients = [
            dict(id=str(account), borrower_id=str(borrower), account_reference=ref,
                 full_name=name, status="active", company_id=str(self.company), branch_id=str(self.branch),
                 private_note=PRIVATE_MARKER)
            for account, borrower, ref, name in (
                (self.account, self.borrower, FIRST_REF, FIRST_NAME),
                (self.second_account, self.second_borrower, SECOND_REF, SECOND_NAME))
        ]
        self.loan = dict(id=str(self.loan_id), borrower_id=str(self.borrower), company_id=str(self.company),
                         branch_id=str(self.branch), loan_reference=LOAN_REF, folio_number="FIXTURE-FOLIO",
                         status="active", principal_amount="200.00", total_repayable="240.02",
                         amount_paid="120.01", balance="120.01", installment_amount="120.01",
                         is_overdue=False, maturity_date="2027-01-23", first_payment_due="2027-01-23",
                         installments=[dict(id=str(uuid4()), installment_number=1, due_date="2027-01-23",
                             total_due="120.01", paid_amount="0.00", status="pending"),
                             dict(id=str(uuid4()), installment_number=9, due_date="2026-01-01",
                             total_due="999.99", paid_amount="0.00", status="pending", is_superseded=True)],
                         private_note=PRIVATE_MARKER)
        self.doc = dict(id=str(self.document_id), reference=DOCUMENT_REF, document_type="national_id",
                        mime_type="application/pdf", size_bytes=67, created_at="2026-12-30T12:00:00+00:00",
                        storage_path=PRIVATE_MARKER)
        self.delayed = delayed
        self.first_profile_started, self.release_first_profile = Event(), Event()
        self.first_profile_count = 0
        self.lock = Lock()
        self.provider_reads = []
        self.identity_reads = []
        self.searches = []
        self.profile_accounts = []
        self.loan_borrowers = []
        self.wrong_borrower = False
        self.wrong_profile = False
        self.on_profile = None

    def _token(self, uid):
        return jwt.encode(dict(user_id=str(uid), token_type="access",
                               session_jti=secrets.token_hex(8), exp=int(time.time())+600),
                          self.key, algorithm="RS256")

    def respond(self, request):
        assert request.url.scheme == "https" and request.url.host == "api.loanhub.co.ls"
        assert not request.url.port and "cookie" not in request.headers
        assert request.method == "GET", "No provider non-read method in lending review"
        path, params = request.url.path, dict(request.url.params)
        auth = request.headers["authorization"]
        if path == "/api/v1/auth/me":
            assert not params
            if auth == "Bearer " + self.token:
                uid, tenant = self.user, self.company
            else:
                assert auth == "Bearer " + self.foreign_token
                uid, tenant = self.foreign_user, self.foreign_company
            with self.lock:
                self.identity_reads.append(uid)
            return httpx.Response(200, json=dict(id=str(uid), role=self.role, is_active=True,
                is_verified=True, must_change_password=False, memberships=[dict(company_id=str(tenant),
                branch_id=str(self.branch), role=self.role, is_active=True)]))
        assert auth == "Bearer " + self.token
        assert request.headers["x-company-id"] == str(self.company)
        assert request.headers["x-active-role"] == self.role
        with self.lock:
            self.provider_reads.append((path, params))
        if path == "/api/v1/loans/":
            if "borrower_id" in params:
                borrower = params["borrower_id"]
                assert params == {"borrower_id": borrower, "limit": "500"}
                assert borrower in (str(self.borrower), str(self.second_borrower))
                with self.lock:
                    self.loan_borrowers.append(borrower)
                if self.wrong_borrower:
                    return httpx.Response(200, json=[{**self.loan,
                        "borrower_id": str(self.second_borrower), "loan_reference": FOREIGN_MARKER}])
                return httpx.Response(200, json=[self.loan] if borrower == str(self.borrower) else [])
            assert params == {"skip": "0", "limit": "100"}
            return httpx.Response(200, json=[self.loan])
        if path == "/api/v1/loans/" + str(self.loan_id):
            assert not params
            return httpx.Response(200, json=self.loan)
        if path == "/api/v1/branches/":
            assert params == {"limit": "100", "skip": "0"}
            return httpx.Response(200, json=[
                dict(id=str(self.branch), company_id=str(self.company), name="Synthetic Lending Branch", is_active=True),
                dict(id=str(self.other_branch), company_id=str(self.company), name=FOREIGN_MARKER, is_active=True)])
        if path in ("/api/v1/professional/direct-applications", "/api/v1/credit-committee/cases"):
            assert not params
            return httpx.Response(200, json=[])
        base = "/api/v1/company-clients"
        if path == base:
            search = params.get("search", "")
            expected = {"limit": "100", "branch_id": str(self.branch)}
            if search:
                expected["search"] = search
            assert params == expected
            assert search in ("", "fixture-failure")
            with self.lock:
                self.searches.append(search)
                failed = self.searches.count("fixture-failure") == 1 and search == "fixture-failure"
            if failed:
                return httpx.Response(200, json=[{**self.clients[0], "branch_id": str(self.other_branch),
                                       "account_reference": FOREIGN_MARKER, "full_name": FOREIGN_MARKER}])
            return httpx.Response(200, json=self.clients)
        row = next((row for row in self.clients if path in (
                    base + "/" + row["id"], base + "/" + row["id"] + "/profile",
                    base + "/" + row["id"] + "/kyc-review")), None)
        assert row is not None and not params, "Unreviewed synthetic provider route"
        if path.endswith("/kyc-review"):
            return httpx.Response(200, json={**row, "status": "verified", "eligible": False,
                "identity_verified": True, "address_verified": True, "phone_verified": True,
                "revision": PRIVATE_MARKER, "reviewed_at": "2026-12-30T12:00:00+00:00"})
        if not path.endswith("/profile"):
            return httpx.Response(200, json=row)
        first = row["id"] == str(self.account)
        with self.lock:
            self.profile_accounts.append(row["id"])
            if first:
                self.first_profile_count += 1
                hold = self.delayed and self.first_profile_count == 2
            else:
                hold = False
        if hold:
            self.first_profile_started.set()
            assert self.release_first_profile.wait(12), "Synthetic dialog switch did not complete"
        elif self.delayed and not first:
            assert self.first_profile_started.wait(3), "First document read did not start"
            self.release_first_profile.set()
        if self.on_profile:
            self.on_profile()
        profile = self.clients[1] if self.wrong_profile else row
        return httpx.Response(200, json={"client": profile, "documents": [self.doc] if first else []})
