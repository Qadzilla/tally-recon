"""Fail if any given file (or every tracked file) holds a secret or real bank data.

Secrets: token-like strings and .env files. Real bank data: anything inside a Tally
workspace (.tally/), a snapshot other than the bundled sandbox one, and a CSV that looks
like a bank's own statement export (the synthetic fixtures use other layouts).

Usage: python scripts/scan_secrets.py [files...]
With no arguments, scans every file tracked by git.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from tally.rho.redact import contains_token_like

BUNDLED_SNAPSHOT = "python/src/tally/data/sandbox_snapshot.json.gz"
# First lines of real exports: Bank of America checking/savings, and its credit cards.
EXPORT_HEADERS = (
    ("Running Bal.", "Beginning balance as of"),
    ("Posted Date,Reference Number,Payee,Address,Amount",),
)

SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".gz", ".woff", ".woff2", ".pdf"}


def tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files"], capture_output=True, text=True, check=True)  # noqa: S607 - git on PATH
    return [line for line in out.stdout.splitlines() if line]


def real_data(name: str, head: str = "") -> str | None:
    """Why a file looks like real bank data, or None. ``head`` is its first few lines."""
    path = Path(name)
    if ".tally" in path.parts:
        return "is inside a Tally workspace; workspaces hold real data and stay local"
    if name.endswith(".json.gz") and path.as_posix() != BUNDLED_SNAPSHOT:
        return "is a snapshot; only the bundled sandbox snapshot is committed"
    if path.suffix.lower() == ".csv" and any(all(m in head for m in h) for h in EXPORT_HEADERS):
        return "looks like a bank statement export; keep real statements out of the repository"
    return None


def _head(path: Path) -> str:
    with path.open(encoding="utf-8", errors="ignore") as f:
        return "".join(f.readline() for _ in range(12))


def main(args: list[str]) -> int:
    files = args or tracked_files()
    bad = []
    for name in files:
        path = Path(name)
        if not path.is_file():
            continue
        problem = real_data(name, _head(path) if path.suffix.lower() == ".csv" else "")
        if problem:
            bad.append(f"{name}: {problem}")
            continue
        if path.suffix in SKIP_SUFFIXES:
            continue
        if path.name == ".env" or (path.name.startswith(".env.") and path.name != ".env.example"):
            bad.append(f"{name}: .env files must not be committed")
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if contains_token_like(text):
            bad.append(f"{name}: contains a token-like string")
    for line in bad:
        print(line)
    print(f"secret scan: {len(files)} files checked, {len(bad)} problem(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
