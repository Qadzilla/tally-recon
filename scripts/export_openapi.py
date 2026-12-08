"""Write the API's OpenAPI schema to web/openapi.json (the dashboard's types come from it).

Usage (repo root):
    uv --project python run python scripts/export_openapi.py           # write
    uv --project python run python scripts/export_openapi.py --check   # exit 1 if stale
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TARGET = REPO / "web" / "openapi.json"


def render() -> str:
    from tally.api.app import create_app  # noqa: PLC0415 - keep --help fast

    with tempfile.TemporaryDirectory() as tmp:
        spec = create_app(Path(tmp)).openapi()
    return json.dumps(spec, indent=2) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    text = render()
    if args.check:
        if not TARGET.exists() or TARGET.read_text() != text:
            print("web/openapi.json is out of date; run scripts/export_openapi.py")
            return 1
        print("web/openapi.json is current")
        return 0
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(text)
    print(f"wrote {TARGET.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
