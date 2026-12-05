"""Read-only preflight for a registration gate closure release (no deployment)."""
import argparse
import ast
from pathlib import Path
import re
import subprocess

PROFILES = {
    "loanhub": (
        "apps/backend/routers/batlokoa_new_only_registration_production.py",
        "production_release_approved",
    ),
    "batlokoa": (
        "backend/app/staff_registration_command_routes.py",
        "production_registration_approved",
    ),
}


def git(repo, *args):
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, check=True
    )
    return result.stdout


def expected_closure(source, name):
    tree = ast.parse(source)
    functions = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == name
    ]
    if len(functions) != 1 or not isinstance(functions[0], ast.FunctionDef):
        raise ValueError("Expected exactly one synchronous release gate")
    function = functions[0]
    body = function.body
    if ast.get_docstring(function) is not None:
        body = body[1:]
    if (
        function.decorator_list
        or function.args.posonlyargs or function.args.args
        or function.args.kwonlyargs or function.args.vararg or function.args.kwarg
        or len(body) != 1
        or not isinstance(body[0], ast.Return)
        or not isinstance(body[0].value, ast.Constant)
        or body[0].value.value is not True
    ):
        raise ValueError("Active gate must be a simple unconditional literal True")
    lines = source.splitlines(keepends=True)
    index = body[0].lineno - 1
    if lines[index].strip() != b"return True":
        raise ValueError("Expected a standalone literal return True")
    lines[index] = lines[index].replace(b"return True", b"return False", 1)
    return b"".join(lines)


def verify(repo, profile, active, candidate):
    for sha in (active, candidate):
        if re.fullmatch(r"[0-9a-f]{40}", sha) is None:
            raise ValueError("Use exact 40-character commit SHAs")
        if git(repo, "cat-file", "-t", sha).strip() != b"commit":
            raise ValueError("Both references must identify commits")
    if active == candidate:
        raise ValueError("Recovery requires a new forward release")
    git(repo, "merge-base", "--is-ancestor", active, candidate)
    path, name = PROFILES[profile]
    changed = git(repo, "diff", "--no-renames", "--name-only", "-z", active, candidate)
    if changed != path.encode() + b"\0":
        raise ValueError("Recovery must change only the registration gate file")
    for sha in (active, candidate):
        entry = git(repo, "ls-tree", sha, "--", path)
        if not entry.startswith(b"100644 blob "):
            raise ValueError("Gate must remain a regular nonexecutable file")
    original = git(repo, "show", f"{active}:{path}")
    proposed = git(repo, "show", f"{candidate}:{path}")
    if proposed != expected_closure(original, name):
        raise ValueError("Recovery must only change the gate return True to False")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--profile", choices=PROFILES, required=True)
    parser.add_argument("--active", required=True)
    parser.add_argument("--candidate", required=True)
    args = parser.parse_args()
    try:
        verify(args.repo, args.profile, args.active, args.candidate)
    except (ValueError, SyntaxError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Recovery preflight refused: {exc}\n")
    print("PASS: forward gate closure only; independent review, CI and deployment still required.")


if __name__ == "__main__":
    main()
