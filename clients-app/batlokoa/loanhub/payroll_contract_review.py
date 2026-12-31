"""Isolated compatibility review of the actual checked-out LoanHub payroll code.

This is a test harness, NOT a runtime CDAS service. It loads the actual pure
payroll/affordability modules and the selected read/verification handler bodies
from LoanHub's source, avoiding import/startup of LoanHub's entire API and DB.
Only I/O dependencies are faked: scanned document bytes/text, CDAS reply and
its audit recorder, tenant context, policy query and optional compute workers.
No registration submission, network access, real employee or durable write.
"""
import ast
from dataclasses import replace
from datetime import date
from decimal import Decimal, ROUND_DOWN
import enum
import importlib.util
import io
import json
from pathlib import Path
import secrets
from threading import BoundedSemaphore
import time
from types import ModuleType, SimpleNamespace
from typing import Annotated, Iterable
import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4
import sys

import httpx
from fastapi import Depends, FastAPI, File, Form, HTTPException, Response, UploadFile, status
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from backend.app.staff_authorization import VerifiedStaffIdentity
from loanhub.budget import PATH, Payroll, install
from loanhub.payroll_review import CAPABILITY, PATH as PAYROLL_PATH, PayrollReviewService, install as install_payroll
from loanhub.gateway import API, PUBLIC

SOURCE = Path(sys.argv.pop(1)).resolve()
NID, EMPLOYEE = "111111111111", "0000421"
DOB = "1992-02-29"
FILES = {"identity": ("fixture-id.pdf", b"%PDF-1.4\nSYNTHETIC-ID\n%%EOF", "application/pdf"),
         "payslip": ("fixture-pay.pdf", b"%PDF-1.4\nSYNTHETIC-PAY\n%%EOF", "application/pdf")}


def module(name, **values):
    obj = ModuleType(name)
    vars(obj).update(values)
    sys.modules[name] = obj
    if "." in name:
        parent, field = name.rsplit(".", 1)
        setattr(sys.modules[parent], field, obj)
    return obj


def load(name, source):
    spec = importlib.util.spec_from_file_location(name, source)
    obj = importlib.util.module_from_spec(spec)
    sys.modules[name] = obj
    setattr(sys.modules[name.rsplit(".", 1)[0]], name.rsplit(".", 1)[1], obj)
    spec.loader.exec_module(obj)
    return obj


def definitions(path, names, namespace):
    """Compile only the exact reviewed, undecorated source definitions."""
    selected = []
    for node in ast.parse(path.read_text()).body:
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


UserRole = definitions(SOURCE/"database/models/enums.py", {"UserRole"}, {"enum":enum})["UserRole"]
actual_scope = definitions(SOURCE/"core/access_control.py",
    {"LENDING_ROLES", "COMPANY_MANAGEMENT_ROLES", "require_tenant_roles", "assert_branch_scope"},
    dict(UserRole=UserRole, TenantContext=object, Iterable=Iterable, UUID=UUID,
         HTTPException=HTTPException, status=status))
actual_cdas_lending = definitions(SOURCE/"routers/cdas_api.py", {"_require_lending_user"},
    dict(TenantContext=object, HTTPException=HTTPException, LENDING_ROLES=actual_scope["LENDING_ROLES"],
         require_tenant_roles=actual_scope["require_tenant_roles"]))["_require_lending_user"]


def fixture_file(name):
    filename, raw, mime = FILES[name]
    return UploadFile(io.BytesIO(raw), filename=filename, headers={"content-type": mime})


class Review(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(sys.modules))
        self.ctx = SimpleNamespace(company_id=uuid4(), branch_id=uuid4(), user=SimpleNamespace(id=uuid4()),
            staff=SimpleNamespace(role=UserRole.LOAN_OFFICER), is_platform_admin=False)
        self.now = int(time.time())
        self.scan = dict(national_id=NID, first_name="Sample Middle", last_name="Borrower",
                         date_of_birth=DOB)
        self.slip = dict(staff=EMPLOYEE, gross="4500.01", deductions="1500.11", net="2999.90")
        self.employee = dict(EmployeeNo=EMPLOYEE, Name="Sample Middle", Surname="Borrower", DOB=DOB)
        self.cdas_calls = []
        self.audit = []
        self.db = MagicMock()
        self.policy = SimpleNamespace(id=uuid4(), version=1, dependant_allowance=100,
            living_expense_buffer=100, disposable_income_usage_percent=80, max_dti_percent=50,
            max_installment_income_percent=40, min_verified_net_income=500,
            min_disposable_after_installment=900)
        self.db.query.return_value.filter.return_value.first.return_value = self.policy

        def scan(raw):
            assert raw == FILES["identity"][1]
            return self.scan.copy()

        def slip(raw):
            assert raw == FILES["payslip"][1]
            return self.slip.copy()

        async def lookup(number):
            assert number == EMPLOYEE
            self.cdas_calls.append(number)
            return self.employee.copy()

        def audit(_db, **kw):
            assert _db is self.db and kw["environment"] == "test"
            self.audit.append(kw["source_reference"])

        def blocked(*_a, **_kw):
            raise AssertionError("External compute is prohibited in this review")

        module("database")
        module("database.config")
        module("database.config.config", settings=SimpleNamespace(SECRET_KEY=secrets.token_hex(32)))
        module("database.models")
        module("database.models.borrower", Borrower=object)
        module("database.models.origination", OriginationPolicy=type("OriginationPolicy", (),
                                                                     {"company_id": object()}))
        module("services")
        module("services.registration_id_scan", slots=BoundedSemaphore(1), scan=scan)
        module("services.registration_payslip", preview=slip)
        def validate(raw, **kwargs):
            assert raw in [f[1] for f in FILES.values()] and kwargs["declared_mime"] == "application/pdf"
            return "application/pdf", "pdf"
        def scan_content(raw):
            assert raw in [f[1] for f in FILES.values()]
        module("services.file_service", _scan_content=scan_content, _validate_content=validate)
        module("services.polyglot_runtime_service", workload_routing_mode=lambda _: "off",
               java_underwriting_rules=blocked, rust_affordability_assessment=blocked,
               record_parity_mismatch=blocked)
        module("routers")
        module("routers.cdas_api", _require_lending_user=actual_cdas_lending,
               _prepare_cdas_business_operation=lambda *a, **kw: "test",
               _company_cdas_environment=lambda *a: "test",
               get_company_cdas_client=lambda *a, **kw: SimpleNamespace(get_employee_details=lookup),
               _record_cdas_business_operation=audit, CdasError=type("CdasError",(Exception,),{}))
        self.payroll = load("services.registration_payroll", SOURCE/"services/registration_payroll.py")
        self.payroll.time = SimpleNamespace(time=lambda: self.now)
        load("services.quick_loan_affordability_service", SOURCE/"services/quick_loan_affordability_service.py")

        # Compile exact selected definitions, not a reimplemented formula.
        # Exclude the full router module and every mutation endpoint from the review.
        source_path = SOURCE/"routers/company_clients.py"
        tree = ast.parse(source_path.read_text())
        names = {"BudgetMoney", "PayslipIncome", "RegistrationBudget", "registration_budget",
                 "registration_payroll_check"}
        selected = [node for node in tree.body
                    if (getattr(node, "name", None) in names or
                        (isinstance(node, ast.Assign) and len(node.targets) == 1 and
                         getattr(node.targets[0], "id", None) == "BudgetMoney"))]
        assert len(selected) == len(names)
        assert all(not getattr(node, "decorator_list", []) for node in selected)
        self.route = module("routers.review_contract")
        async def preflight(kind, upload):
            assert kind in ("national_id","payslip") and upload.content_type == "application/pdf"
        vars(self.route).update(Annotated=Annotated, Decimal=Decimal,
            ROUND_DOWN=ROUND_DOWN, BaseModel=BaseModel, Field=Field, Response=Response,
            Session=object, TenantContext=object, Depends=Depends, Form=Form, File=File,
            UUID=UUID, UploadFile=UploadFile, HTTPException=HTTPException, get_db=lambda:self.db,
            get_tenant_context=lambda:self.ctx, require_tenant_roles=actual_scope["require_tenant_roles"],
            LENDING_ROLES=actual_scope["LENDING_ROLES"], assert_branch_scope=actual_scope["assert_branch_scope"],
            _preflight_registration_file=preflight, run_in_threadpool=run_in_threadpool,
            time=lambda:self.now)
        exec(compile(ast.Module(body=selected, type_ignores=[]), str(source_path), "exec"),vars(self.route))
        app = FastAPI()
        app.post("/registration-payroll-check")(self.route.registration_payroll_check)
        self.payroll_http = self.enterContext(TestClient(app, base_url="https://fixture.invalid"))
        self.addCleanup(self.assert_no_writes)

        # The actual Batlokoa read-only gateway forwards an authenticated budget
        # to LoanHub's exact registration_budget implementation, not a fake formula.
        staff = VerifiedStaffIdentity(self.ctx.user.id,self.ctx.company_id,"LOAN_OFFICER",True,
                                      frozenset({self.ctx.branch_id}))
        self.staff = staff
        self.record = SimpleNamespace(access_token="synthetic",csrf_token="proof",logout_event_id=self.ctx.user.id)
        cfg = SimpleNamespace(store=SimpleNamespace(resolve=lambda cookie:
            self.record if cookie=="review" else None),
            verifier=SimpleNamespace(verify=lambda _:self.staff,_use_staff_context=False,_allow_unverified_company_owner=False))
        self.bridge_calls = 0
        def payroll_transport(request):
            assert str(request.url)==API+"/api/v1/company-clients/registration-payroll-check"
            assert request.method=="POST"
            assert request.headers["authorization"]=="Bearer synthetic"
            assert request.headers["x-company-id"]==str(self.ctx.company_id)
            assert request.headers["x-active-role"]==self.staff.role.lower()
            assert "cookie" not in request.headers
            assert b"fixture-id.pdf" not in request.content and b"fixture-pay.pdf" not in request.content
            self.bridge_calls += 1
            result=self.payroll_http.post("/registration-payroll-check", content=request.content,
                        headers={"content-type":request.headers["content-type"]})
            return httpx.Response(result.status_code, content=result.content,
                                  headers={"content-type":result.headers["content-type"]})
        self.review = PayrollReviewService(company=self.ctx.company_id, key=b"s"*32,
                                           transport=httpx.MockTransport(payroll_transport))
        self.budget_calls = []
        def budget(request):
            assert str(request.url)==API+"/api/v1/company-clients/registration-budget"
            assert request.method=="POST"
            assert request.headers["x-company-id"]==str(self.ctx.company_id)
            assert request.headers["x-active-role"]==self.staff.role.lower()
            self.budget_calls.append(json.loads(request.content))
            try:
                result=self.route.registration_budget(self.route.RegistrationBudget.model_validate_json(request.content),
                                                       Response(),self.db,self.ctx)
            except (HTTPException, ValidationError) as error:
                return httpx.Response(getattr(error,"status_code",422),json={"code":"DENIED"})
            return httpx.Response(200,json=result)
        gateway=FastAPI()
        install(gateway,cfg,self.ctx.company_id,transport=httpx.MockTransport(budget),review=self.review)
        install_payroll(gateway,cfg,self.ctx.company_id,self.review)
        self.browser=self.enterContext(TestClient(gateway,base_url=PUBLIC,
            headers={"origin":PUBLIC,"sec-fetch-site":"same-origin","x-csrf-token":"proof"},
            cookies={"__Host-batlokoa_staff_session":"review","__Host-batlokoa_staff_csrf":"proof"}))

    def assert_no_writes(self):
        for operation in ("add", "flush", "commit", "delete", "execute", "rollback"):
            getattr(self.db,operation).assert_not_called()

    def verify(self, **changes):
        fields=dict(given_names="Sample Middle",surname="Borrower",date_of_birth=DOB,
                    national_id=NID,employee_no=EMPLOYEE,branch_id=str(self.ctx.branch_id))
        return self.payroll_http.post("/registration-payroll-check",data={**fields,**changes},files=FILES)

    def bridge_verify(self, **changes):
        fields=dict(given_names="Sample Middle",surname="Borrower",date_of_birth=DOB,
                    national_id=NID,employee_no=EMPLOYEE,branch_id=str(self.ctx.branch_id))
        return self.browser.post(PAYROLL_PATH,data={**fields,**changes},files=FILES)

    def estimate(self, income, **changes):
        fields=dict(branch_id=str(self.ctx.branch_id),payroll=income,tracked="600.00",loanhub="300.00",
                    debt="100.00",payroll_debt="400.00",living="500.00",dependants=2)
        return self.browser.post(PATH,json={**fields,**changes})

    def test_match_and_cents_via_real_budget(self):
        # Absence of NID in the simulated CDAS payload is intentional.
        self.assertNotIn("NID",self.employee)
        capability=self.browser.post(CAPABILITY,json={"branch_id":str(self.ctx.branch_id)})
        self.assertEqual(capability.json(),{"available":True,"synthetic_only":True,"can_submit":False})
        self.assertEqual(self.bridge_calls,0)
        matched=self.bridge_verify()
        self.assertEqual(matched.status_code,200,matched.text)
        result=matched.json()
        self.assertEqual(self.cdas_calls,[EMPLOYEE])
        self.assertEqual(self.audit,[EMPLOYEE])  # in-memory recorder, not a ledger write
        self.assertNotIn(NID,matched.text)
        self.assertNotIn(DOB,matched.text)
        self.assertIn("no-store",matched.headers["cache-control"])
        self.assertEqual(result["income"]["net"],"2999.90")
        estimate=self.estimate(result["income"],review_scope=result["review_scope"])
        self.assertEqual(estimate.status_code,200,estimate.text)
        self.assertEqual(estimate.json(),dict(source="matched_payslip",disposable="1599.90",
            estimate="499.95",monthly_commitments="1000.00",outside_payroll="600.00",
            allowances="300.00",minimum_remaining="900.00",remaining="1099.95",
            limiting_factors=["debt_ratio"],payroll_debt="400.00"))
        self.assertNotIn(result["proof"],estimate.text)
        self.assertIn("no-store",estimate.headers["cache-control"])
        self.assertNotIn("net",self.budget_calls[0])
        self.assertNotIn("branch_id",self.budget_calls[0])
        self.assertNotIn("review_scope",self.budget_calls[0])
        self.assertNotIn(result["review_scope"],estimate.text)

    def test_owner_copy_actual_payroll_and_budget_are_advisory(self):
        self.staff = replace(self.staff, role="COMPANY_OWNER_COPY", company_wide_scope=True,
                             branch_ids=frozenset())
        self.ctx.staff.role = UserRole.COMPANY_OWNER_COPY
        self.test_match_and_cents_via_real_budget()
        # Even a wide role cannot reuse a review seal from another branch.
        result = self.bridge_verify().json()
        calls = len(self.budget_calls)
        denied = self.estimate(result["income"], review_scope=result["review_scope"], branch_id=str(uuid4()))
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(len(self.budget_calls), calls)

    def test_name_dob_employee_and_uncertain_date_denials(self):
        for changed, expected in (({"Name":"Other"},"PAYSLIP_NAME_MISMATCH"),
                                  ({"DOB":"1992-02-28"},"PAYSLIP_DOB_MISMATCH"),
                                  ({"DOB":"03/04/1992"},"not verified"),
                                  ({"DOB":None},"not verified"),
                                  ({"EmployeeNo":"0000999"},"different employee")):
            original=self.employee.copy()
            self.employee.update(changed)
            response=self.verify()
            self.assertEqual(response.status_code,422,response.text)
            self.assertIn(expected,response.text)
            self.assertNotIn("proof",response.text)
            self.assertNotIn(DOB,response.text)
            self.employee=original
        self.employee.update(DOB="29/02/1992",Name=" SAMPLE  MIDDLE ",Surname="borrower")
        self.assertEqual(self.verify().status_code,200)

    def test_input_and_scan_mismatch_before_any_cdas(self):
        for fields in ({"date_of_birth":"1992-02-28"},{"given_names":"Different"},
                       {"branch_id":str(uuid4())}):
            self.assertIn(self.verify(**fields).status_code,(403,422))
        self.scan["national_id"]="222222222222"
        self.assertEqual(self.verify().status_code,422)
        self.scan["national_id"]=NID
        self.slip["staff"]="0000999"
        self.assertEqual(self.verify().status_code,422)
        self.assertEqual(self.cdas_calls,[])
        self.assertEqual(self.audit,[])

    def test_unbalanced_pay_does_not_release_income(self):
        self.slip["gross"]="4500.02"
        response=self.verify()
        self.assertEqual(response.status_code,200)
        self.assertIsNone(response.json()["income"])
        self.assertEqual(self.estimate(None).status_code,422)

    def test_expiry_and_tampering_rejected_without_estimate(self):
        result=self.bridge_verify().json()
        income=result["income"]
        for changed in ({"net":"3000.90","gross":"4501.01"},{"signature":"0"*64}):
            response=self.estimate({**income,**changed},review_scope=result["review_scope"])
            self.assertEqual(response.status_code,403)
            with self.assertRaises(HTTPException):
                self.payroll.checked_income(self.ctx,"test",self.route.PayslipIncome(**{**income,**changed}))
            self.assertNotIn("estimate",response.json())
        self.assertEqual(self.estimate(income,review_scope=result["review_scope"],payroll_debt="1500.12").status_code,422)
        wrong_company=SimpleNamespace(company_id=uuid4(),user=self.ctx.user)
        with self.assertRaises(HTTPException):
            self.payroll.checked_income(wrong_company,"test",self.route.PayslipIncome(**income))
        self.now=result["expires_at"]
        # The gateway's clock is independently checked before and after upstream.
        with patch("loanhub.budget.time",return_value=self.now):
            old_calls=len(self.budget_calls)
            self.assertEqual(self.estimate(income,review_scope=result["review_scope"]).status_code,422)
            self.assertEqual(len(self.budget_calls),old_calls)
        with self.assertRaises(HTTPException):
            self.payroll.checked_income(self.ctx,"test",self.route.PayslipIncome(**income))

    def test_bridge_name_dob_and_scope_denials(self):
        for updates in ({"Name":"Other"},{"DOB":"1992-02-28"},{"DOB":None}):
            original=self.employee.copy()
            self.employee.update(updates)
            denied=self.bridge_verify()
            self.assertEqual(denied.status_code,422)
            self.assertEqual(denied.json(),{"code":"PAYROLL_REVIEW_UNAVAILABLE"})
            self.employee=original
        calls=self.bridge_calls
        self.assertEqual(self.bridge_verify(branch_id=str(uuid4())).status_code,403)
        self.assertEqual(self.bridge_calls,calls)
        result=self.bridge_verify().json()
        self.record=SimpleNamespace(**{**vars(self.record),"logout_event_id":uuid4()})
        self.assertEqual(self.estimate(result["income"],review_scope=result["review_scope"]).status_code,403)
        self.assertFalse(self.budget_calls)

    def test_proof_requires_same_names_dob_branch_and_documents(self):
        matched=self.verify().json()
        payload=SimpleNamespace(payroll_proof=matched["proof"],branch_id=self.ctx.branch_id,
            national_id=NID,cdas_employee_number=EMPLOYEE,first_name="Sample",middle_name="Middle",
            last_name="Borrower",date_of_birth=date.fromisoformat(DOB))
        self.payroll.require_proof(self.ctx,"test",payload,"national_id",
                                  fixture_file("identity"),fixture_file("payslip"))
        for key,changed in (("first_name","Different"),("date_of_birth",date(1992,2,28)),
                            ("branch_id",uuid4()),("cdas_employee_number","0000999")):
            with self.assertRaises(HTTPException):
                self.payroll.require_proof(self.ctx,"test",SimpleNamespace(**{**vars(payload),key:changed}),
                                          "national_id",fixture_file("identity"),fixture_file("payslip"))
        with self.assertRaises(HTTPException):
            self.payroll.require_proof(self.ctx,"test",payload,"national_id",
                                       fixture_file("payslip"),fixture_file("payslip"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
