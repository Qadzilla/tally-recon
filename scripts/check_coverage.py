"""Enforce per-package (and per-file) line-coverage floors from a Cobertura coverage.xml.

Usage: python scripts/check_coverage.py coverage.xml

The floors below are the project's quality bar. Lowering one to get a green build is not
allowed (see CONTRIBUTING.md). Packages are added here as they are built.
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

FLOORS = {
    "tally/reconcile": 90,
    "tally/insights": 90,
    "tally/rho": 90,
    "tally/models": 90,
    "tally/ingest": 90,
    "tally/ai": 90,
    # Files named in the quality bar get their own floor, so a well-covered package
    # cannot hide a poorly covered file.
    "tally/ai/validators.py": 90,
}
OVERALL_FLOOR = 85


def main(path: str) -> int:
    root = ET.parse(Path(path)).getroot()  # noqa: S314 - trusted local file
    per_key: dict[str, list[int]] = {}
    total_hit = total_lines = 0
    for cls in root.iter("class"):
        filename = cls.get("filename", "")
        rel = filename[filename.index("tally/") :] if "tally/" in filename else filename
        lines = cls.findall("./lines/line")
        hit = sum(1 for line in lines if int(line.get("hits", "0")) > 0)
        total_hit += hit
        total_lines += len(lines)
        for key in FLOORS:
            if rel == key or rel.startswith(f"{key}/"):
                acc = per_key.setdefault(key, [0, 0])
                acc[0] += hit
                acc[1] += len(lines)
    failed = False
    for key, floor in FLOORS.items():
        hit, n = per_key.get(key, [0, 0])
        pct = 100 * hit // n if n else 0
        status = "ok" if pct >= floor else "FAIL"
        failed |= pct < floor
        print(f"{key:24s} {pct:3d}% (floor {floor}%) {status}")
    overall = 100 * total_hit // total_lines if total_lines else 0
    print(f"{'overall':24s} {overall:3d}% (floor {OVERALL_FLOOR}%)")
    failed |= overall < OVERALL_FLOOR
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
