"""Enforce per-package line-coverage floors from a Cobertura coverage.xml.

Usage: python scripts/check_coverage.py coverage.xml

The floors below are the project's quality bar. Lowering one to get a green build is not
allowed (see CONTRIBUTING.md). Packages are added here as they are built.
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET  # noqa: S405 - parsing our own coverage report, not untrusted XML
from pathlib import Path

FLOORS = {
    "tally/reconcile": 90,
    "tally/insights": 90,
    "tally/rho": 90,
    "tally/models": 90,
    "tally/ingest": 90,
    "tally/ai": 90,
}
OVERALL_FLOOR = 85


def main(path: str) -> int:
    root = ET.parse(Path(path)).getroot()  # noqa: S314 - trusted local file
    per_pkg: dict[str, list[int]] = {}
    total_hit = total_lines = 0
    for cls in root.iter("class"):
        filename = cls.get("filename", "")
        lines = cls.findall("./lines/line")
        hit = sum(1 for line in lines if int(line.get("hits", "0")) > 0)
        total_hit += hit
        total_lines += len(lines)
        for pkg in FLOORS:
            key = pkg.split("/", 1)[1]
            if filename.startswith(f"{key}/") or f"/{key}/" in filename or filename.startswith(pkg):
                acc = per_pkg.setdefault(pkg, [0, 0])
                acc[0] += hit
                acc[1] += len(lines)
    failed = False
    for pkg, floor in FLOORS.items():
        hit, n = per_pkg.get(pkg, [0, 0])
        pct = 100 * hit // n if n else 0
        status = "ok" if pct >= floor else "FAIL"
        failed |= pct < floor
        print(f"{pkg:24s} {pct:3d}% (floor {floor}%) {status}")
    overall = 100 * total_hit // total_lines if total_lines else 0
    print(f"{'overall':24s} {overall:3d}% (floor {OVERALL_FLOOR}%)")
    failed |= overall < OVERALL_FLOOR
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
