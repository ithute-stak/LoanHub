"""Static contract checks for the pinned web and gateway sources."""
import ast
from pathlib import Path
import re
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


def source(name):
    return (ROOT / name).read_text(encoding="utf-8")


class Contracts(unittest.TestCase):
    def test_staff_gateway_routes(self):
        flutter = source("lib/staff_gateway.dart")
        routes = set()
        for path in (ROOT / "backend/app").glob("staff*routes.py"):
            routes.update(re.findall(r'@router\.(get|post)\("([^"]+)"', path.read_text()))
        for method, path in (
            ("post", "login"), ("get", "session"), ("post", "logout"), ("get", "clients"),
            ("post", "clients/national-id-check"), ("get", "clients/registration-employers"),
            ("get", "clients/registration-branches"), ("post", "clients/registration-preflight"),
            ("get", "clients/registration-readiness"), ("post", "clients/register"),
        ):
            url = "/api/v1/staff/" + path
            self.assertIn(url, flutter)
            self.assertIn((method, url), routes)

    def test_registration_release_remains_off(self):
        code = ast.parse(source("backend/app/staff_registration_command_routes.py"))
        guard = next(n for n in code.body if getattr(n, "name", "") == "production_registration_approved")
        self.assertIs(ast.literal_eval(guard.body[-1].value), False)

    def test_customer_read_path(self):
        self.assertIn("/api/v1/me/portal", source("lib/borrower_web.dart"))
        self.assertIn('prefix="/api/v1/me/portal"', source("backend/app/borrower_portal.py"))
        self.assertIn("/api/v1/auth/login", source("lib/borrower_browser_web.dart"))
        self.assertIn('get("/api/v1/auth/login"', source("backend/app/auth_routes.py"))

    def test_no_demo_entry(self):
        package = source("loanhub/build.sh")
        image = source("loanhub/package_review.sh")
        build = source("loanhub/compile_web.sh")
        self.assertNotIn("lib/main.dart", build)
        normal, review = build.split('if test "${2:-}" = --review-picker;', 1)
        self.assertEqual(normal.count("--no-web-resources-cdn"), 2)
        self.assertEqual(review.count("--no-web-resources-cdn"), 1)
        self.assertIn("--target test/payroll_bridge_browser.dart", review)
        self.assertIn("python3 -B -m loanhub.stage", package)
        self.assertIn('sh loanhub/compile_web.sh "$work"', package)
        self.assertIn("flutter pub get --offline", build)
        self.assertIn("flutter analyze --no-pub --no-fatal-infos", build)
        self.assertIn("flutter test --no-pub", build)
        for target in ("company_web", "borrower_web"):
            self.assertIn("--target lib/" + target + ".dart", build)
            self.assertIn("void main()", source("lib/" + target + ".dart"))
        self.assertIn("cp borrower-index.html web/index.html", build)
        self.assertLess(package.index("sh loanhub/compile_web.sh"), package.index("-m loanhub.web_build"))
        self.assertIn('sh loanhub/package_review.sh "$work" "$BATLOKOA_WHEELS"', package)
        self.assertLess(image.index("-m loanhub.web_build"), image.index("docker build"))
        route = source("loanhub/Caddyfile.example")
        self.assertIn("handle_path /borrower/*", route)
        self.assertIn("@api path /api/* /healthz", route)
        self.assertNotIn("header_down Location", route)
        self.assertIn("reverse_proxy company:8080", route)

    def test_private_routing_rehearsal_has_no_activation(self):
        package = source("loanhub/package_review.sh")
        route = source("loanhub/routing_review.sh")
        probe = source("loanhub/routing_probe.py")
        self.assertIn("docker build --network=none --pull=false", package)
        self.assertNotIn("docker push", package)
        self.assertNotIn("docker run", package)
        self.assertIn("docker network create --internal", route)
        self.assertIn("{{.Internal}}", route)
        self.assertIn("{{len .HostConfig.PortBindings}}", route)
        self.assertIn("--network none", route)
        self.assertIn("http:\\/\\/batlokoa.co.ls", route)
        self.assertIn("probe rollback-check", route)
        self.assertIn("cmp", route)
        self.assertNotIn("--publish", route)
        self.assertIn('ROUTER = "http://router"', probe)
        self.assertIn("NoRedirect", probe)
        self.assertNotIn("/clients/register", probe)

    def test_browser_smoke_uses_private_trusted_tls_and_no_release_actions(self):
        shell = source("loanhub/browser_review.sh")
        browser = source("loanhub/browser_review.cjs")
        self.assertIn("test -z \"$(ip route show default)\"", shell)
        self.assertIn('test -z "$(ip -6 route show default)"', shell)
        self.assertIn('sql:$HOME/.pki/nssdb', shell)
        self.assertIn('openssl verify -CAfile ca.pem -verify_hostname batlokoa.co.ls', shell)
        self.assertNotIn("--no-sandbox", browser)
        self.assertNotIn("--ignore-certificate-errors", browser)
        self.assertNotIn("--disable-web-security", browser)
        self.assertIn("server.listen(0,'127.0.0.1'", browser)
        # The synthetic cross-origin identity journey adds exactly one
        # additional loopback host. All other names remain unresolvable.
        self.assertIn(
            "'--host-resolver-rules=MAP batlokoa.co.ls 127.0.0.1, '+"
            "(oidc?'MAP auth.ithute.co.ls 127.0.0.1, ':'')+'MAP * ~NOTFOUND'",
            browser)
        self.assertEqual(browser.count("--host-resolver-rules="), 1)
        self.assertIn("window.isSecureContext", browser)
        self.assertIn("document.cookie", browser)
        self.assertIn("assert.deepEqual(crossOrigin,[])", browser)
        self.assertNotIn("/api/v1/staff/clients/register", browser)

    def test_company_build_retains_released_attendance_features(self):
        # Preserve the original production UI switches without activating any
        # server feature or introducing location monitoring into the review.
        upstream = source(".github/workflows/publish-production-attendance.yml")
        step = upstream.split("name: Compile production attendance web", 1)[1].split("- name:", 1)[0]
        released = set(re.findall(r"--dart-define=([A-Z_]+)=true", step))
        self.assertEqual(len(released), 6)
        build = source("loanhub/compile_web.sh")
        company = build.split("flutter build web", 2)[1]
        borrower = build.split("flutter build web", 2)[2]
        self.assertEqual(set(re.findall(r"--dart-define=([A-Z_]+)=true", company)),
                         released | {"STAFF_LENDING_ENABLED"})
        self.assertNotIn("--dart-define=", borrower)
        self.assertNotIn("STAFF_MONITORING_ENABLED=true", build)
        self.assertNotIn("STAFF_LOGIN_LOCATION_ENABLED=true", build)

    def test_packaging_preserves_portal_specific_permissions(self):
        import tempfile
        from loanhub.stage import stage
        with tempfile.TemporaryDirectory() as work:
            stage(Path(work))
            # Use the reviewed upstream attendance policy for staff only.
            config = Path(work) / "review-nginx"
            company = (config / "company.conf").read_text()
            borrower = (config / "borrower.conf").read_text()
            self.assertEqual(company, source("deploy/nginx.attendance-staging.conf"))
            self.assertEqual(borrower, source("deploy/nginx.conf"))
            for app, text in (("company", company), ("borrower", borrower)):
                flags = re.findall(r'Permissions-Policy "([^"]+)"', text)
                self.assertEqual(len(flags), 5)
                self.assertEqual(set(flags), {"camera=(), microphone=(), geolocation=" +
                                                    ("(self)" if app == "company" else "()")})
                self.assertEqual(text.count('X-Frame-Options "DENY"'), 5)
            self.assertIn('cp "$work/review-nginx/$app.conf" "$work/$app/deploy/nginx.conf"',
                          source("loanhub/package_review.sh"))

    def test_portal_pages_resolve_their_own_bootstrap(self):
        from loanhub.web_build import check_entry, portal_page
        template = source("web/index.html")
        company = portal_page(template, "company")
        borrower = portal_page(template, "borrower")
        self.assertIn('<base href="/">', company)
        self.assertIn('<base href="/borrower/">', borrower)
        for html in (company, borrower):
            self.assertIn("Batlokoa", html)
            self.assertNotIn("wallet and payments", html)
        for html in (company, borrower.replace('src="flutter', 'src="/flutter'),
                     borrower.replace('src="flutter', 'src="https://other.invalid/flutter'),
                     borrower.replace("</head>", '<base href="/"></head>')):
            with self.assertRaises(ValueError):
                check_entry(html, "borrower")

    def test_missing_or_linked_bundles_block_packaging(self):
        import tempfile
        from loanhub.web_build import verify_bundles
        with tempfile.TemporaryDirectory() as tmp:
            build = Path(tmp)
            with self.assertRaisesRegex(ValueError, "Missing or linked company"):
                verify_bundles(build)
            (build / "company").mkdir()
            with self.assertRaisesRegex(ValueError, "Missing or empty company file index.html"):
                verify_bundles(build)
            (build / "company/index.html").symlink_to(ROOT / "web/index.html")
            with self.assertRaisesRegex(ValueError, "Missing or linked company"):
                verify_bundles(build)

    def test_retained_debts_are_not_dropped_from_preview(self):
        import tempfile
        from loanhub.stage import stage
        with tempfile.TemporaryDirectory() as work:
            stage(Path(work))
            page = (Path(work) / "lib/staff_client_registration_screen.dart").read_text()
            dialog = (Path(work) / "lib/budget_preview.dart").read_text()
            # Registration's capture contract rejects hidden retained debt rows.
            payload = (Path(work) / "lib/staff_client_registration_payload.dart").read_text()
            self.assertIn("!hasExistingLoans && externalDebts.isNotEmpty", payload)
            # Both advisory dialogs capture every retained row in an
            # immutable list (even when the has-loans flag is off), pass
            # it without filtering, and invalidate if the rows change.
            for method, boundary in (("_openManualReview", "bool get _governmentPreparationAvailable"),
                                     ("_openGovernmentReview", "bool _hasExistingLoans")):
                body = page.split(f"Future<void> {method}()", 1)[1].split(boundary, 1)[0]
                self.assertIn("final loans = _hasExistingLoans;", body)
                self.assertIn(
                    "final payments = List<String>.unmodifiable(\n"
                    "        _externalDebt.map((row) => row['installment_amount']!.text));",
                    body)
                self.assertIn("instalments: payments", body)
                self.assertIn("hasLoans: loans", body)
                self.assertIn("scopeCurrent: scopeCurrent", body)
                self.assertIn("loans == _hasExistingLoans", body)
                self.assertIn(
                    "listEquals(payments, _externalDebt.map((row) => row['installment_amount']!.text).toList())",
                    body)
            self.assertIn("!widget.hasLoans && widget.instalments.isNotEmpty", dialog)
            self.assertIn("if (_payrollAvailable && tracked != null) FilledButton", dialog)
            self.assertIn("Re-enable existing loans or remove the retained debt entries", dialog)

    def test_government_document_workflow_is_not_activated(self):
        import tempfile
        from loanhub.stage import stage
        with tempfile.TemporaryDirectory() as work:
            stage(Path(work))
            lib = Path(work) / "lib"
            screen = (lib / "staff_client_registration_screen.dart").read_text()
            self.assertIn("this.payrollReview,", screen)
            self.assertIn("widget.payrollReview != null", screen)
            # The production entry points and staff navigation never inject
            # the capability. Neither the UI nor the gateway may secretly
            # activate a live verification route.
            for path in lib.rglob("*.dart"):
                self.assertNotIn("payrollReview:", path.read_text(), str(path))
                if path.name != "government_payroll_review.dart":
                    self.assertNotIn("/registration-payroll-check", path.read_text(), str(path))
                    self.assertNotIn("discoverSynthetic(", path.read_text(), str(path))
            for path in (Path(work) / "gateway").rglob("*.py"):
                if path.name != "payroll_review.py":
                    self.assertNotIn("/registration-payroll-check", path.read_text(), str(path))
            review = (lib / "government_payroll_review.dart").read_text()
            self.assertIn("required this.verify", review)
            self.assertIn("capability['synthetic_only'] != true", review)
            self.assertIn("capability['can_submit'] != false", review)
            self.assertIn("gateway.origin.toString() != 'https://batlokoa.co.ls'", review)
            self.assertIn("..followRedirects = false", review)
            server = (Path(work) / "gateway/loanhub/payroll_review.py").read_text()
            self.assertIn("type(transport) is not httpx.MockTransport", server)
            self.assertIn("if payroll_review is not None:", (Path(work) / "gateway/loanhub/gateway.py").read_text())
            self.assertIn("review_scope", (lib / "budget_preview.dart").read_text())
            self.assertIn("scopeCurrent: () => current", review)
            self.assertIn("requiresMatchedPayroll: true", review)
            self.assertNotIn("localStorage", review)
            self.assertNotIn("sessionStorage", review)
            self.assertNotIn(".post(", review)
            self.assertIn("PayrollDocument.maxBytes", (lib / "payroll_file_picker_web.dart").read_text())
            self.assertTrue((Path(work) / "test/government_payroll_review_test.dart").is_file())

    def test_native_picker_rehearsal_is_test_only(self):
        build = source("loanhub/compile_web.sh")
        browser = source("loanhub/browser_review.cjs")
        fixture = source("loanhub/payroll_picker_browser.dart")
        package = source("loanhub/package_review.sh")
        self.assertIn('if test "${2:-}" = --review-picker;', build)
        self.assertIn("dart compile js -O2 test/payroll_picker_browser.dart", build)
        self.assertIn("build/picker-review/main.js", build)
        self.assertIn("for app in company borrower;", package)
        self.assertNotIn("picker-review", package)
        self.assertIn("Page.setInterceptFileChooserDialog", browser)
        self.assertIn("DOM.setFileInputFiles", browser)
        self.assertIn("if (!persistent) await pickerReview(pageSocket)", browser)
        self.assertIn("Picker review made an API request", browser)
        self.assertIn("await choosePayrollDocument(PayrollDocumentKind.identity)", fixture)
        self.assertNotIn("http.", fixture)
        self.assertNotIn("payroll_picker_browser", source("lib/company_web.dart"))

    def test_compiled_payroll_transport_is_review_only(self):
        build = source("loanhub/compile_web.sh")
        package = source("loanhub/package_review.sh")
        browser = source("loanhub/browser_review.cjs")
        persistence = source("loanhub/persistent_review_test.py")
        fixture = source("loanhub/payroll_bridge_browser.dart")
        self.assertIn("--output build/payroll-review", build)
        self.assertNotIn("payroll-review", package)
        self.assertNotIn("payroll_bridge_browser", source("lib/company_web.dart"))
        self.assertIn("PayrollReviewAccess.discoverSynthetic(gateway, branch)", fixture)
        self.assertIn("createStaffGateway()", fixture)
        self.assertIn("GovernmentPayrollReview(gateway: gateway", fixture)
        self.assertNotIn("gateway.client.post", fixture)
        self.assertNotIn("access.verify(", fixture)
        self.assertIn("SYNTHETIC BROWSER ID", browser)
        self.assertIn("SYNTHETIC BROWSER PAY", browser)
        self.assertIn("DOM.setFileInputFiles", browser)
        self.assertIn("Estimated monthly instalment limit M499.95", browser)
        self.assertIn("--payroll-gateway", browser)
        self.assertIn("PayrollReviewService(company=company", persistence)
        self.assertIn("PostgresStaffSessionStore(connect", persistence)
        self.assertIn("test_synthetic_payroll_browser_transport_and_staff_session_isolation",
                      source("loanhub/run_persistence_review.sh"))

    def test_review_stack_is_private(self):
        spec = yaml.safe_load(source("loanhub/compose.review.yaml"))
        self.assertEqual(spec["networks"], {"isolated": {"internal": True}})
        for service in spec["services"].values():
            self.assertEqual(service["profiles"], ["review"])
            self.assertEqual(service["networks"], ["isolated"])
            self.assertEqual(service["pull_policy"], "never")
            self.assertNotIn("ports", service)
            self.assertNotIn("volumes", service)

    def test_staged_staff_reads_use_current_session(self):
        from loanhub.stage import stage
        import subprocess
        import sys
        import tempfile
        with tempfile.TemporaryDirectory() as work:
            stage(Path(work))
            fixture = Path(work) / "gateway/loanhub/staff_lending_fixture.py"
            self.assertFalse(fixture.exists())  # test-only; never packaged
            fixture.write_text(source("loanhub/staff_lending_fixture.py"), encoding="utf-8")
            subprocess.run([sys.executable, "-B", "-"], input=source("loanhub/staff_flow.py"),
                           text=True, cwd=Path(work) / "gateway", check=True)

    def test_overlay_in_temporary_workspace(self):
        from loanhub.stage import stage
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as work:
            copy = Path(work) / "lib"
            stage(Path(work))
            from loanhub.web_build import check_entry
            check_entry((Path(work) / "web/index.html").read_text(), "company")
            check_entry((Path(work) / "borrower-index.html").read_text(), "borrower")
            gateway = Path(work) / "gateway/backend/app"
            for path in (Path(work) / "gateway").rglob("*.py"):
                compile(path.read_bytes(), str(path), "exec")
            callback = (gateway / "auth_routes.py").read_text()
            self.assertIn('href="/borrower/"', callback)
            self.assertIn('href="/"', source("backend/app/auth_routes.py"))
            borrower = (copy / "borrower_web.dart").read_text()
            self.assertIn("documentsAvailable: current['agreement_documents_available'] == true", borrower)
            self.assertIn("if (!widget.documentsAvailable) return;", borrower)
            self.assertIn("Contact your Batlokoa branch.", borrower)
            self.assertIn("document_review=False", source("loanhub/gateway.py"))
            widget_test = (Path(work) / "test/borrower_agreement_test.dart").read_text()
            self.assertIn("documentsAvailable: false", widget_test)
            self.assertIn("expect(requests, 0)", widget_test)
            self.assertFalse((Path(work) / ".github").exists())
            self.assertFalse((Path(work) / "gateway/backend/tests").exists())
            import sys
            subprocess.run([sys.executable, "-B", "-"], input=source("loanhub/customer_flow.py"),
                           text=True, cwd=Path(work) / "gateway", check=True)
            subprocess.run(["node", str(ROOT / "loanhub/portal.test.cjs"),
                            str(gateway / "lending_ui/app.js")], check=True)
            subprocess.run(["node", str(ROOT / "loanhub/lending_frame_browser.test.cjs"),
                            str(Path(work) / "build")], check=True)
            self.assertFalse((Path(work) / "gateway/loanhub/lending_frame_browser.cjs").exists())
            page = (copy / "staff_client_registration_screen.dart").read_text()
            self.assertIn("!_possibleExistingIdentity", page)
            self.assertIn("_checkedBranch == _branch", page)
            self.assertIn("const {'private', 'ngo', 'other'}", page)
            self.assertEqual(page.count("builder: (_) => BudgetPreview("), 1)
            overlay = (copy / "budget_preview.dart").read_text()
            self.assertIn("/api/v1/staff/clients/registration-budget", overlay)
            self.assertNotIn("/clients/register", overlay)
            self.assertNotIn("company_id", overlay)
