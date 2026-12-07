"""Fail if any given file (or every tracked file) contains a token-like string.

Usage: python scripts/scan_secrets.py [files...]
With no arguments, scans every file tracked by git.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from tally.rho.redact import contains_token_like

SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".gz", ".woff", ".woff2", ".pdf"}


def tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files"], capture_output=True, text=True, check=True)  # noqa: S607 - git on PATH
    return [line for line in out.stdout.splitlines() if line]


def main(args: list[str]) -> int:
    files = args or tracked_files()
    bad = []
    for name in files:
        path = Path(name)
        if path.suffix in SKIP_SUFFIXES or not path.is_file():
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
