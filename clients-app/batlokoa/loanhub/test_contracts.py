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
        build = source("loanhub/build.sh")
        self.assertNotIn("lib/main.dart", build)
        self.assertEqual(build.count("--no-web-resources-cdn"), 2)
        self.assertIn("python3 -B -m loanhub.stage", build)
        for target in ("company_web", "borrower_web"):
            self.assertIn("--target lib/" + target + ".dart", build)
            self.assertIn("void main()", source("lib/" + target + ".dart"))
        self.assertIn('<base href="/borrower/">', build)
        route = source("loanhub/Caddyfile.example")
        self.assertIn("handle_path /borrower/*", route)
        self.assertIn("@api path /api/* /healthz", route)
        self.assertNotIn("header_down Location", route)
        self.assertIn("reverse_proxy company:8080", route)

    def test_review_stack_is_private(self):
        spec = yaml.safe_load(source("loanhub/compose.review.yaml"))
        self.assertEqual(spec["networks"], {"isolated": {"internal": True}})
        for service in spec["services"].values():
            self.assertEqual(service["profiles"], ["review"])
            self.assertEqual(service["networks"], ["isolated"])
            self.assertEqual(service["pull_policy"], "never")
            self.assertNotIn("ports", service)
            self.assertNotIn("volumes", service)

    def test_overlay_in_temporary_workspace(self):
        from loanhub.stage import stage
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as work:
            copy = Path(work) / "lib"
            stage(Path(work))
            gateway = Path(work) / "gateway/backend/app"
            for path in (Path(work) / "gateway").rglob("*.py"):
                compile(path.read_bytes(), str(path), "exec")
            callback = (gateway / "auth_routes.py").read_text()
            self.assertIn('href="/borrower/"', callback)
            self.assertIn('href="/"', source("backend/app/auth_routes.py"))
            self.assertFalse((Path(work) / ".github").exists())
            self.assertFalse((Path(work) / "gateway/backend/tests").exists())
            import sys
            subprocess.run([sys.executable, "-B", "-"], input=source("loanhub/customer_flow.py"),
                           text=True, cwd=Path(work) / "gateway", check=True)
            subprocess.run(["node", str(ROOT / "loanhub/portal.test.cjs"),
                            str(gateway / "lending_ui/app.js")], check=True)
            page = (copy / "staff_client_registration_screen.dart").read_text()
            self.assertIn("!_possibleExistingIdentity", page)
            self.assertIn("_checkedBranch == _branch", page)
            self.assertIn("const {'private', 'ngo', 'other'}", page)
            self.assertEqual(page.count("builder: (_) => BudgetPreview("), 1)
            overlay = (copy / "budget_preview.dart").read_text()
            self.assertIn("/api/v1/staff/clients/registration-budget", overlay)
            self.assertNotIn("/clients/register", overlay)
            self.assertNotIn("company_id", overlay)
