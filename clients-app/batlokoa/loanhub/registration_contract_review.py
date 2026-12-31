"""Read-only compatibility harness for selected actual LoanHub client handlers.

Compile exact checked-out handler bodies and the actual decision policy. Fake
only the DB/query, storage, tenant authentication and unrelated projection
dependencies. Bridge requests in-process through ASGI and HTTPX MockTransport.
No real documents, database connections, network or registration commands.
"""
import ast
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import enum
import importlib.util
from io import BytesIO
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from typing import Any, Iterable
import unittest
from unittest.mock import patch
from urllib.parse import quote
from uuid import UUID, uuid4

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field, model_validator

from backend.app.staff_authorization import StaffAccessDenied, VerifiedStaffIdentity
from backend.app.loanhub_registration_review import (
    LoanHubRegistrationReview, RegistrationIdentityReviewUnavailable,
)
from loanhub.gateway import API

# Only the unrelated session dependency is stubbed for this Desk contract
# harness. The staged HTTP session handlers have separate regression tests.
login = ModuleType("backend.app.staff_login_routes")
login.COOKIE = "synthetic"
login.CSRF_COOKIE = "synthetic-csrf"
login.NO_STORE = {"Cache-Control": "no-store"}
login._config = lambda _request: None
with patch.dict(sys.modules, {login.__name__: login}):
    from backend.app.company_lending import Command, Denied, Desk

SOURCE = Path(sys.argv.pop(1)).resolve()
NID = "SYNTHETIC-NID-0001"
TOKEN = "synthetic-test-only"
PDF = b"%PDF-1.4\nSynthetic fixture only\n%%EOF"


def definitions(path, names, namespace):
    """Select exact dependency definitions without importing application startup."""
    tree = ast.parse(path.read_text())
    selected = []
    for node in tree.body:
        name = getattr(node, "name", None)
        if isinstance(node, ast.AnnAssign):
            name = getattr(node.target, "id", None)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            name = getattr(node.targets[0], "id", None)
        if name in names:
            assert not getattr(node, "decorator_list", [])
            selected.append(node)
    assert len(selected) == len(names)
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


actual_roles = definitions(SOURCE/"database/models/enums.py", {"UserRole", "LoanStatus", "InstallmentStatus", "RepaymentType", "RiskLevel"}, {"enum":enum})
actual_scope = definitions(SOURCE/"core/access_control.py",
    {"LENDING_ROLES", "COMPANY_MANAGEMENT_ROLES", "COMPANY_CONFIGURATION_ROLES",
     "require_tenant_roles", "assert_branch_scope", "guard_company_configuration"},
    dict(UserRole=actual_roles["UserRole"], TenantContext=object, Iterable=Iterable, UUID=UUID,
         HTTPException=HTTPException, status=status))
UserRole = actual_roles["UserRole"]
actual_file_constants = definitions(SOURCE/"routers/company_clients.py",
    {"CLIENT_FILE_LINK_TYPE", "PROFILE_IMAGE_CATEGORY", "PROFILE_DOCUMENT_CATEGORIES",
     "PROFILE_CATEGORY_DOCUMENT_TYPES"}, {})
actual_schema = definitions(SOURCE/"database/schemas/company_clients.py",
    {"CompanyClientProfileDocumentRead"}, dict(BaseModel=BaseModel, Field=Field, UUID=UUID, datetime=datetime))
actual_loan_schema = definitions(SOURCE/"database/schemas/loan.py",
    {"RepaymentInstallmentRead", "LoanRenewalCycleRead", "LoanRead"},
    dict(BaseModel=BaseModel, Field=Field, model_validator=model_validator,
         UUID=UUID, datetime=datetime, date=date, Decimal=Decimal, Any=Any,
         **{key: actual_roles[key] for key in
            ("LoanStatus", "InstallmentStatus", "RepaymentType", "RiskLevel")}))




class Column:
    """Minimal SQL predicate collaborator for fixture rows, no SQL engine."""
    def __init__(self, name, transform=lambda v: v):
        self.name, self.transform = name, transform

    def __eq__(self, other):
        return lambda row: self.transform(getattr(row, self.name)) == other

    def in_(self, values):
        return lambda row: getattr(row, self.name) in values

    def is_(self, value):
        return lambda row: getattr(row, self.name) is value

    def desc(self):
        return self.name


def model(name, columns):
    return type(name, (), {column: Column(column) for column in columns.split()})


Account = model("CompanyBorrowerAccount", "id company_id")
Profile = model("BorrowerKYCProfile", "borrower_id")
Document = model("ManagedFile", "id company_id linked_entity_type linked_entity_id category is_deleted")
Legacy = model("LegacyLoanCapture", "id national_id")
Borrower = model("Borrower", "id")
Loan = model("ClientCompanyLoan", "borrower_id company_id branch_id created_at id")


class FixtureQuery:
    def __init__(self, rows):
        self.rows = list(rows)

    def filter(self, *predicates):
        self.rows = [row for row in self.rows if all(p(row) for p in predicates)]
        return self

    def first(self):
        return self.rows[0] if self.rows else None

    def one_or_none(self):
        if len(self.rows) > 1:
            raise AssertionError("Duplicate fixture records")
        return self.first()

class FixtureLoanQuery(FixtureQuery):
    """The exact handler selects/filter-orders these synthetic rows only."""
    def filter(self, *predicates):
        return FixtureLoanQuery(row for row in self.rows if all(p(row) for p in predicates))

    def order_by(self, *fields):
        assert fields == ("created_at", "id")
        return FixtureLoanQuery(sorted(self.rows, key=lambda row:
            (row.created_at, row.id), reverse=True))

    def offset(self, value):
        return FixtureLoanQuery(self.rows[value:])

    def limit(self, value):
        return FixtureLoanQuery(self.rows[:value])

    def all(self):
        return self.rows


class Review(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(sys.modules))
        self.company, self.branch, self.borrower, self.account, self.doc, self.user = (uuid4() for _ in range(6))
        self.ctx = SimpleNamespace(company_id=self.company, branch_id=self.branch,
            is_platform_admin=False, staff=SimpleNamespace(role=UserRole.LOAN_OFFICER))
        self.actor = VerifiedStaffIdentity(self.user, self.company, "LOAN_OFFICER", True, frozenset({self.branch}))
        self.now = datetime.now(timezone.utc).replace(tzinfo=None)
        self.account_row = SimpleNamespace(id=self.account, company_id=self.company, branch_id=self.branch,
            borrower_id=self.borrower, status="active", updated_at=self.now)
        self.profile = SimpleNamespace(borrower_id=self.borrower, company_id=self.company, status="verified",
            updated_at=self.now, reviewed_at=self.now, expires_at=self.now+timedelta(days=30),
            sanctions_hit=False, fraud_flag=False, politically_exposed=False, adverse_media_hit=False,
            identity_verified=True, address_verified=True, phone_verified=True)
        self.document = SimpleNamespace(id=self.doc, company_id=self.company, linked_entity_type=actual_file_constants["CLIENT_FILE_LINK_TYPE"],
            linked_entity_id=str(self.account), category=actual_file_constants["PROFILE_DOCUMENT_CATEGORIES"]["national_id"],
            is_deleted=False, scan_status="clean", original_name="PRIVATE-FIXTURE-ID.pdf",
            reference="FIXTURE-FILE", mime_type="application/pdf", size_bytes=len(PDF),
            description="PRIVATE-FIXTURE", is_confidential=True, created_at=self.now)
        self.accounts, self.profiles, self.documents, self.legacy = [self.account_row], [self.profile], [self.document], []
        self.person, self.exposure = None, dict(already_company_client=False, has_existing_loans=False)

        installment = dict(id=uuid4(), installment_number=1, due_date=date(2027,1,23),
            principal_due=Decimal("100.00"), interest_due=Decimal("20.01"), fee_due=Decimal("0.00"),
            total_due=Decimal("120.01"), paid_amount=Decimal("0.00"), status="pending", paid_at=None)
        self.loan_row = SimpleNamespace(id=uuid4(), borrower_id=self.borrower, company_id=self.company,
            branch_id=self.branch, created_at=self.now, loan_request_id=None, loan_offer_id=None,
            loan_reference="SYNTHETIC-REAL-SCHEMA-LOAN", folio_number="SYNTHETIC-FOLIO",
            folio_company_code="SYN", folio_group_code="SYN", folio_sequence=1, origination_channel="fixture",
            principal_amount=Decimal("100.00"), interest_rate=Decimal("20.01"), processing_fee=Decimal("0.00"),
            total_repayable=Decimal("120.01"), repayment_type="monthly", repayment_period=1,
            installment_amount=Decimal("120.01"), calculation_method="fixture", calculation_breakdown={"private":"PRIVATE-FIXTURE"},
            approved_at=self.now, disbursed_at=self.now, first_payment_due=date(2027,1,23),
            maturity_date=date(2027,1,23), amount_paid=Decimal("0.00"), balance=Decimal("120.01"),
            status="active", risk_level="low", is_overdue=False, installments=[
                installment,
                {**installment, "id":uuid4(), "installment_number":2, "is_superseded":True},
                {**installment, "id":uuid4(), "installment_number":3, "superseded_by_cycle_id":uuid4()}])
        foreign = lambda **changes: SimpleNamespace(**{**vars(self.loan_row), "id":uuid4(),
                                           "loan_reference":"FOREIGN-SYNTHETIC", **changes})
        self.loan_rows = [self.loan_row, foreign(borrower_id=uuid4()), foreign(company_id=uuid4()),
                          foreign(branch_id=uuid4())]
        self.io = []
        self.overrides = {}
        self.queries = {Account: self.accounts, Profile: self.profiles, Document: self.documents}
        self.services = ModuleType("services")
        sys.modules["services"] = self.services
        spec = importlib.util.spec_from_file_location("services.assisted_registration_review",
            SOURCE/"services/assisted_registration_review.py")
        policy = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = policy
        spec.loader.exec_module(policy)
        self.services.assisted_registration_review = policy

        names = {"AssistedRegistrationReviewRequest", "review_assisted_registration",
                 "_client_kyc", "_kyc_snapshot", "client_kyc_review",
                 "_profile_document_read", "_client_file_or_404", "read_company_client_profile_file"}
        tree = ast.parse((SOURCE/"routers/company_clients.py").read_text())
        selected = [node for node in tree.body if getattr(node, "name", None) in names]
        self.assertEqual({node.name for node in selected}, names)
        paths = {"review_assisted_registration": ("post", "/registration-review"),
                 "client_kyc_review": ("get", "/{account_id}/kyc-review"),
                 "read_company_client_profile_file": ("get", "/{account_id}/files/{file_id}/content")}
        for node in selected:
            if node.name in paths:
                method, path = paths[node.name]
                self.assertEqual(len(node.decorator_list), 1)
                decorator = node.decorator_list[0]
                self.assertEqual(ast.unparse(decorator.func), "router."+method)
                self.assertEqual(ast.literal_eval(decorator.args[0]), path)
                node.decorator_list = []
            else:
                self.assertFalse(node.decorator_list)

        def get_context(request: Request):
            self.assertEqual(request.headers["authorization"], "Bearer "+TOKEN)
            self.assertEqual(request.headers["x-company-id"], str(self.company))
            self.assertEqual(request.headers["x-active-role"], self.actor.role.lower())
            return self.ctx

        def find_person(db, nid):
            self.assertIs(db, self)
            self.assertEqual(nid, NID)
            self.io.append("identity")
            return self.person

        def exposure(db, *, borrower, company_id):
            self.assertIs(db, self)
            self.assertEqual(company_id, self.ctx.company_id)
            self.assertIs(borrower, self.person.user.borrower_profile if self.person else None)
            return self.exposure.copy()

        def account_or_404(db, *, account_id, company_id):
            self.assertIs(db, self)
            row = self.query(Account).filter(Account.id == account_id, Account.company_id == company_id).one_or_none()
            if not row:
                raise HTTPException(404, "Not found")
            return row

        def content(record):
            self.assertIs(record, self.document)
            self.io.append("storage")
            return PDF

        def transform(column, operation):
            return Column(column.name, lambda value: operation(column.transform(value)))

        scope = dict(UUID=UUID, BaseModel=BaseModel, Field=Field, Depends=Depends, Query=Query,
            HTTPException=HTTPException, Session=object, TenantContext=object,
            get_db=lambda: self, get_tenant_context=get_context, datetime=datetime, timezone=timezone,
            CompanyBorrowerAccount=Account, BorrowerKYCProfile=Profile, Borrower=Borrower,
            LegacyLoanCapture=Legacy, ManagedFile=Document,
            func=SimpleNamespace(lower=lambda c: transform(c, str.lower), trim=lambda c: transform(c, str.strip)),
            require_tenant_roles=actual_scope["require_tenant_roles"],
            assert_branch_scope=actual_scope["assert_branch_scope"], LENDING_ROLES=actual_scope["LENDING_ROLES"],
            find_person_by_national_id=find_person,
            borrower_existing_loan_exposure=exposure, company_client_or_404=account_or_404,
            read_file_bytes=content, quote=quote, BytesIO=BytesIO, StreamingResponse=StreamingResponse,
            **{k:v for k,v in actual_file_constants.items() if not k.startswith("__")},
            CompanyClientProfileDocumentRead=actual_schema["CompanyClientProfileDocumentRead"])
        exec(compile(ast.Module(body=selected, type_ignores=[]), "LoanHub company_clients selected handlers", "exec"), scope)
        app = FastAPI()
        base = "/api/v1/company-clients"
        for name, (method, path) in paths.items():
            getattr(app, method)(base+path)(scope[name])

        # The full account/profile projection handlers are not loaded. The
        # synthetic profile uses the real document projection + Pydantic
        # schema (including private metadata) to test the facade allowlist.
        @app.get(base+"/{account_id}")
        def account(account_id: UUID, request: Request):
            ctx = get_context(request)
            row = account_or_404(self, account_id=account_id, company_id=ctx.company_id)
            actual_scope["assert_branch_scope"](ctx, row.branch_id)
            return vars(row)

        @app.get(base+"/{account_id}/profile")
        def profile(account_id: UUID, request: Request):
            row = account(account_id, request)
            return dict(client=row, documents=[scope["_profile_document_read"](self.document)])


        # Execute the checked-out GET handler with the checked-out response
        # schemas and enums. Only query and identity collaborators are synthetic.
        loan_tree = ast.parse((SOURCE/"routers/loans.py").read_text())
        list_loans, = [node for node in loan_tree.body if getattr(node,"name",None) == "list_loans"]
        decorator, = list_loans.decorator_list
        self.assertEqual(ast.unparse(decorator.func), "router.get")
        self.assertEqual(ast.literal_eval(decorator.args[0]), "/")
        self.assertEqual(ast.unparse(decorator.keywords[0].value), "list[LoanRead]")
        list_loans.decorator_list = []
        def resolve_context(db, user, company, role):
            self.assertIs(db,self)
            self.assertEqual(user.role, self.ctx.staff.role)
            self.assertEqual(company, str(self.company))
            self.assertEqual(role, self.actor.role.lower())
            return SimpleNamespace(company_id=self.ctx.company_id, branch_id=self.ctx.branch_id,
                                   role=self.ctx.staff.role)
        def loan_user(request: Request):
            get_context(request)
            return SimpleNamespace(role=self.ctx.staff.role)
        loan_ns = dict(Query=Query, Header=Header, UUID=UUID, Depends=Depends, Session=object,
            User=object, UserRole=UserRole, get_db=lambda:self,
            get_current_active_user=loan_user, resolve_tenant_context=resolve_context,
            loan_list_query=lambda db: FixtureLoanQuery(self.loan_rows), ClientCompanyLoan=Loan,
            COMPANY_MANAGEMENT_ROLES=actual_scope["COMPANY_MANAGEMENT_ROLES"])
        exec(compile(ast.Module(body=[list_loans], type_ignores=[]),
                     "LoanHub loans list handler", "exec"),loan_ns)
        app.get("/api/v1/loans/", response_model=list[actual_loan_schema["LoanRead"]])(loan_ns["list_loans"])

        self.upstream = self.enterContext(TestClient(app, base_url=API))
        self.client = self.enterContext(httpx.Client(transport=httpx.MockTransport(self.respond), trust_env=False))
        self.adapter = LoanHubRegistrationReview(origin=API, client=self.client)

    def query(self, model_type):
        self.io.append("query")
        if model_type is Legacy.id:
            return FixtureQuery(self.legacy)
        return FixtureQuery(self.queries[model_type])

    def respond(self, req):
        self.assertEqual(req.url.host, httpx.URL(API).host)
        self.assertNotIn("cookie", req.headers)
        self.assertNotIn(NID, str(req.url))
        self.assertTrue(req.method == "GET" or req.url.path.endswith("/registration-review"))
        response = self.upstream.request(req.method, req.url.raw_path.decode(), headers=req.headers, content=req.content)
        if response.status_code == 200 and req.url.path.endswith(tuple(self.overrides)):
            suffix = next(s for s in self.overrides if req.url.path.endswith(s))
            return httpx.Response(200, json={**response.json(), **self.overrides[suffix]})
        return response

    def review(self, branch=None):
        return self.adapter.review(staff=self.actor, access_token=TOKEN,
            branch_id=branch or self.branch, national_id=" "+NID+" ")

    def desk(self, op, quote_id=None):
        cfg = SimpleNamespace(loanhub_origin=API,
            verifier=SimpleNamespace(_company_id=self.company, _use_staff_context=False))
        desk = Desk(self.client, cfg, self.actor, SimpleNamespace(access_token=TOKEN), "read")
        return desk.run(op, Command(target=self.account, quote=quote_id))

    def test_actual_loan_read_schema_and_scoped_schedule(self):
        result = self.desk("client-loans")
        self.assertEqual(len(result["rows"]), 1)
        record, = result["rows"]
        self.assertEqual(record["loan_reference"], self.loan_row.loan_reference)
        self.assertEqual(record["balance"], "120.01")
        self.assertEqual(record["installment_amount"], "120.01")
        item, = record["schedule"]
        self.assertEqual(item["total_due"], "120.01")
        self.assertNotIn("PRIVATE-FIXTURE",json.dumps(result))
        self.assertNotIn("FOREIGN-SYNTHETIC",json.dumps(result))
        self.loan_row.status = "completed"
        self.loan_row.balance = Decimal("0.00")
        self.loan_row.is_overdue = True
        self.assertFalse(self.desk("client-loans")["rows"][0]["is_overdue"])

    def test_actual_loan_response_duplicate_and_fractional_cents_denied(self):
        self.loan_rows.append(self.loan_row)
        with self.assertRaises(Denied) as duplicate:
            self.desk("client-loans")
        self.assertEqual(duplicate.exception.status,502)
        self.loan_rows.pop()
        self.loan_row.installments.append(self.loan_row.installments[0])
        with self.assertRaises(Denied) as duplicate_schedule:
            self.desk("client-loans")
        self.assertEqual(duplicate_schedule.exception.status,502)
        self.loan_row.installments.pop()
        for row, field in ((vars(self.loan_row),"balance"),(self.loan_row.installments[0],"total_due")):
            old = row[field]
            row[field] = Decimal("120.001")
            with self.assertRaises(Denied) as invalid:
                self.desk("client-loans")
            self.assertEqual(invalid.exception.status,502)
            row[field] = old

    def test_actual_owner_copy_read_role_and_config_denial(self):
        from loanhub.staff_read_scope import READ_MANAGERS, READ_ROLES
        self.assertEqual(READ_ROLES, {role.name for role in actual_scope["LENDING_ROLES"]})
        self.assertEqual(READ_MANAGERS, {role.name for role in actual_scope["COMPANY_MANAGEMENT_ROLES"]})
        self.assertNotIn(UserRole.COMPANY_OWNER_COPY, actual_scope["COMPANY_CONFIGURATION_ROLES"])
        self.actor = replace(self.actor, role="COMPANY_OWNER_COPY", company_wide_scope=True,
                             branch_ids=frozenset())
        self.ctx.staff.role = UserRole.COMPANY_OWNER_COPY
        self.ctx.role = UserRole.COMPANY_OWNER_COPY
        self.ctx.branch_id = None
        self.assertFalse(self.review().can_commit)
        self.assertFalse(self.desk("kyc")["eligible"])
        self.assertEqual(self.desk("document", self.doc).body, PDF)
        with self.assertRaises(HTTPException) as exc:
            actual_scope["guard_company_configuration"](self.ctx)
        self.assertEqual(exc.exception.status_code, 403)

    def test_actual_identity_policy_never_clears_registration(self):
        result = self.review()
        self.assertEqual(result.decision, "new_identity_candidate")
        self.assertFalse(result.can_commit)
        self.assertTrue(result.requires_human_review)
        self.person = SimpleNamespace(user=SimpleNamespace(borrower_profile=SimpleNamespace(private_marker="SYNTHETIC")))
        result = self.review()
        self.assertTrue(result.identity_match_found)
        self.assertEqual(result.decision, "manual_review_required")
        self.assertNotIn("SYNTHETIC", repr(result))
        self.assertFalse(result.can_commit)
        self.person = None
        self.legacy.append(SimpleNamespace(national_id=" "+NID.lower()+" ", company_id=uuid4()))
        result = self.review()
        self.assertTrue(result.legacy_capture_found)
        self.assertEqual(result.decision, "manual_review_required")
        self.assertFalse(result.can_commit)
        self.legacy.clear()
        self.exposure["has_existing_loans"] = True
        self.assertEqual(self.review().decision, "manual_review_required")

    def test_identity_scope_and_contradictory_response_fail_closed(self):
        with self.assertRaises(StaffAccessDenied):
            self.review(uuid4())
        self.assertEqual(self.io, [])
        for overrides in ({"requires_human_review": False}, {"can_commit": True},
                          {"identity_match_found": True}, {"legacy_capture_found": True}):
            self.overrides["/registration-review"] = overrides
            with self.assertRaises(RegistrationIdentityReviewUnavailable):
                self.review()
        self.overrides.clear()
        before = len(self.io)
        self.ctx.branch_id = uuid4()
        with self.assertRaises(RegistrationIdentityReviewUnavailable):
            self.review()
        self.assertEqual(len(self.io), before)
        self.ctx.branch_id = self.branch
        self.ctx.staff.role = UserRole.FINANCE_OFFICER
        with self.assertRaises(RegistrationIdentityReviewUnavailable):
            self.review()

    def test_actual_kyc_status_eligible_and_expiry(self):
        result = self.desk("kyc")
        self.assertEqual(result["status"], "verified")
        self.assertFalse(result["eligible"])
        self.assertTrue(result["identity_verified"])
        self.assertEqual(set(result), {"status","eligible","identity_verified","address_verified","phone_verified",
            "reviewed_at","expires_at","revision"})
        self.profile.status = "under_review"
        self.assertTrue(self.desk("kyc")["eligible"])
        self.profile.sanctions_hit = True
        self.assertFalse(self.desk("kyc")["eligible"])
        self.profile.sanctions_hit = False
        self.profile.expires_at = self.now-timedelta(days=1)
        expired = self.desk("kyc")
        self.assertEqual(expired["status"], "expired")
        self.assertFalse(expired["eligible"])
        self.profiles.clear()
        new = self.desk("kyc")
        self.assertEqual(new["status"], "not_started")
        self.assertTrue(new["eligible"])
        self.assertFalse(new["identity_verified"])

    def test_actual_kyc_rejects_foreign_tenant_profile_or_branch(self):
        for obj, field, value, expected in (
            (self.account_row, "company_id", uuid4(), 404),
            (self.account_row, "branch_id", uuid4(), 403),
            (self.profile, "company_id", uuid4(), 409),
            (self.account_row, "status", "inactive", 409),
        ):
            original = getattr(obj, field)
            setattr(obj, field, value)
            with self.assertRaises(Denied) as err:
                self.desk("kyc")
            self.assertEqual(err.exception.status, expected)
            setattr(obj, field, original)

    def test_kyc_malformed_flags_and_stale_branch_are_not_displayed(self):
        for overrides in ({"eligible": True}, {"identity_verified": "true"}, {"revision": ""},
                          {"reviewed_at": {"private": "fixture"}}):
            self.overrides["/kyc-review"] = overrides
            with self.assertRaises(Denied) as err:
                self.desk("kyc")
            self.assertEqual(err.exception.status, 502)
        # Wide staff may see both branches, but a stale snapshot must not be
        # presented as the exact branch/account just checked.
        self.actor = replace(self.actor, role="COMPANY_OWNER", company_wide_scope=True)
        self.ctx.staff.role = UserRole.COMPANY_OWNER
        self.overrides["/kyc-review"] = {"branch_id":str(uuid4())}
        with self.assertRaises(Denied) as err:
            self.desk("kyc")
        self.assertEqual(err.exception.status, 409)

    def test_actual_document_read_scope_scan_and_private_delivery(self):
        metadata = self.desk("documents")
        self.assertNotIn("PRIVATE-FIXTURE", json.dumps(metadata))
        response = self.desk("document", self.doc)
        self.assertEqual(response.body, PDF)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertNotIn("PRIVATE-FIXTURE", response.headers["content-disposition"])
        self.assertEqual(self.io.count("storage"), 1)
        for field, value in (("company_id", uuid4()), ("linked_entity_id", str(uuid4())),
                             ("linked_entity_type","other"), ("category","other"), ("is_deleted", True),
                             ("scan_status","pending")):
            original = getattr(self.document, field)
            setattr(self.document, field, value)
            with self.assertRaises(Denied) as err:
                self.desk("document", self.doc)
            self.assertEqual(err.exception.status, 404)
            setattr(self.document, field, original)
        with self.assertRaises(Denied) as err:
            self.desk("document", uuid4())
        self.assertEqual(err.exception.status, 403)
        self.assertEqual(self.io.count("storage"), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
