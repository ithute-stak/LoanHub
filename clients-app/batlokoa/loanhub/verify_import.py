"""Check the pinned upstream files offline using only the standard library."""
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "loanhub" / "upstream.sha256"


def verify():
    paths = set()
    for line in MANIFEST.read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ", 1)
        path = ROOT / name
        if (name in paths or path.is_symlink() or not path.resolve().is_relative_to(ROOT)
                or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest):
            raise SystemExit(f"Invalid or changed upstream file {name}")
        paths.add(name)
    if len(paths) != 362:
        raise SystemExit("Incomplete Batlokoa snapshot")
    print(f"Verified {len(paths)} upstream files")
    return paths


if __name__ == "__main__":
    verify()
