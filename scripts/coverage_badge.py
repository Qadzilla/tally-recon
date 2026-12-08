"""Write a coverage badge (SVG) from a Cobertura coverage.xml.

Usage: python scripts/coverage_badge.py coverage.xml coverage.svg

CI runs this on the main branch and publishes the SVG to the `badges` branch, which the
README links to. The percentage is the report's overall line rate, rounded down to a whole
percent so the badge never overstates coverage.
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

TEMPLATE = """\
<svg xmlns="http://www.w3.org/2000/svg" width="104" height="20" role="img" \
aria-label="coverage: {pct}%">
<title>coverage: {pct}%</title>
<rect width="61" height="20" fill="#555"/>
<rect x="61" width="43" height="20" fill="{color}"/>
<g fill="#fff" text-anchor="middle" font-family="Verdana,Geneva,sans-serif" font-size="11">
<text x="30.5" y="14">coverage</text>
<text x="82.5" y="14">{pct}%</text>
</g>
</svg>
"""


def percent(coverage_xml: Path) -> int:
    root = ET.parse(coverage_xml).getroot()  # noqa: S314 - trusted local file
    covered = int(root.attrib["lines-covered"])
    valid = int(root.attrib["lines-valid"])
    return (covered * 100) // valid if valid else 0


def color(pct: int) -> str:
    if pct >= 90:
        return "#2e7d32"
    if pct >= 80:
        return "#9e9d24"
    return "#c62828"


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    pct = percent(Path(argv[0]))
    Path(argv[1]).write_text(TEMPLATE.format(pct=pct, color=color(pct)), encoding="utf-8")
    print(f"coverage badge: {pct}%")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
