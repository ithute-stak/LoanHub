import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_registration_gate_recovery.py"
spec = importlib.util.spec_from_file_location("recovery", SCRIPT)
recovery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery)


class RecoveryTest(unittest.TestCase):
    def git(self, repo, *args):
        return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.DEVNULL).decode().strip()

    def setup_repo(self, repo, profile):
        self.git(repo, "init", "-q")
        self.git(repo, "config", "user.name", "Recovery Test")
        self.git(repo, "config", "user.email", "test@example.invalid")
        path, name = recovery.PROFILES[profile]
        gate = repo / path
        gate.parent.mkdir(parents=True)
        gate.write_text(f'def {name}() -> bool:\n    """Release gate."""\n    return True\n')
        self.git(repo, "add", ".")
        self.git(repo, "commit", "-qm", "active")
        return gate, self.git(repo, "rev-parse", "HEAD")

    def commit(self, repo):
        self.git(repo, "add", ".")
        self.git(repo, "commit", "-qm", "candidate")
        return self.git(repo, "rev-parse", "HEAD")

    def test_exact_gate_closure_both_profiles(self):
        for profile in recovery.PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as directory:
                repo = Path(directory)
                gate, active = self.setup_repo(repo, profile)
                gate.write_text(gate.read_text().replace("return True", "return False"))
                recovery.verify(repo, profile, active, self.commit(repo))

    def test_reject_unrelated_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            gate, active = self.setup_repo(repo, "loanhub")
            gate.write_text(gate.read_text().replace("return True", "return False"))
            (repo / "unrelated").write_text("change")
            with self.assertRaises(ValueError):
                recovery.verify(repo, "loanhub", active, self.commit(repo))

    def test_reject_other_change_in_gate_file(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            gate, active = self.setup_repo(repo, "loanhub")
            gate.write_text(gate.read_text().replace("return True", "return False") + "\nSIDE_EFFECT = True\n")
            with self.assertRaises(ValueError):
                recovery.verify(repo, "loanhub", active, self.commit(repo))

    def test_reject_same_or_backward_release(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            gate, active = self.setup_repo(repo, "loanhub")
            with self.assertRaises(ValueError):
                recovery.verify(repo, "loanhub", active, active)
            gate.write_text(gate.read_text().replace("return True", "return False"))
            closed = self.commit(repo)
            with self.assertRaises(subprocess.CalledProcessError):
                recovery.verify(repo, "loanhub", closed, active)

    def test_reject_nonliteral_gate(self):
        for expression in ("False", "1", "bool(1)"):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                recovery.expected_closure(f"def gate():\n    return {expression}\n".encode(), "gate")


if __name__ == "__main__":
    unittest.main()
