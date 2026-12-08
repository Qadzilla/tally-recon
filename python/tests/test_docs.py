"""The documentation points at things that exist.

docs/VERIFICATION.md maps README claims to tests; a renamed or deleted test must break
this, not leave a claim pointing at nothing. Relative links in the README and docs must
resolve to files in the repository.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT

PYTHON = REPO_ROOT / "python"
# `tests/x.py`, `tests/x.py::name`, or a continuation `::name` after one of those.
TEST_REF = re.compile(r"`(tests/[\w/]+\.py)(?:::(\w+))?`|`::(\w+)`")
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


def _verification_refs() -> list[tuple[str, str | None]]:
    refs: list[tuple[str, str | None]] = []
    for line in (REPO_ROOT / "docs" / "VERIFICATION.md").read_text().splitlines():
        current: str | None = None
        for path, name, continued in TEST_REF.findall(line):
            if path:
                current = path
                refs.append((path, name or None))
            else:
                assert current is not None, f"`::{continued}` with no file before it: {line}"
                refs.append((current, continued))
    return refs


def test_verification_references_real_tests() -> None:
    refs = _verification_refs()
    assert len(refs) > 40
    missing = []
    for path, name in refs:
        file = PYTHON / path
        if not file.exists():
            missing.append(path)
        elif name and not re.search(rf"^def {name}\(", file.read_text(), re.MULTILINE):
            missing.append(f"{path}::{name}")
    assert not missing, f"docs/VERIFICATION.md references missing tests: {missing}"


DOCS = [
    REPO_ROOT / "README.md",
    REPO_ROOT / "CONTRIBUTING.md",
    *sorted((REPO_ROOT / "docs").glob("*.md")),
    *sorted((REPO_ROOT / "docs" / "adr").glob("*.md")),
]


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: str(p.relative_to(REPO_ROOT)))
def test_relative_links_resolve(doc: Path) -> None:
    broken = []
    for target in LINK.findall(doc.read_text()):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        if not (doc.parent / target).exists():
            broken.append(target)
    assert not broken, f"{doc.name}: broken links {broken}"
