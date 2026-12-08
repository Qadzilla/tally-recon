"""Build the bundled sandbox snapshot from recorded fixtures (no network).

Usage (repo root): uv --project python run python scripts/build_snapshot.py

Replays fixtures/rho/cassettes through Tally's own client, so the bundled snapshot is
exactly what the client produces from the recorded sandbox responses.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

from tally.rho.client import BASE_URLS, RhoClient, RhoEnvironment
from tally.rho.recording import ReplayTransport
from tally.rho.redact import Token
from tally.snapshot import BUNDLED_SANDBOX, fetch_snapshot, save_snapshot

ROOT = Path(__file__).resolve().parent.parent
CASSETTES = ROOT / "fixtures" / "rho" / "cassettes"
OUT = ROOT / "python" / "src" / "tally" / "data" / BUNDLED_SANDBOX
# The date the fixtures were recorded; fixed so rebuilding is byte-identical.
RECORDED_AT = datetime(2026, 12, 7, 23, 46, 0, tzinfo=UTC)


def main() -> int:
    base = httpx.URL(BASE_URLS[RhoEnvironment.SANDBOX]).path
    transport = ReplayTransport.from_files(
        [CASSETTES / n for n in ("business.json", "accounts.json", "transactions.json")], base
    )
    with RhoClient(Token("sandbox"), transport=transport, requests_per_minute=100_000) as client:
        snap = fetch_snapshot(client, source="rho-sandbox (recorded fixtures)", now=RECORDED_AT)
    save_snapshot(snap, OUT)
    counts = f"{len(snap.transactions)} transactions, {len(snap.accounts)} accounts"
    print(f"wrote {OUT.relative_to(ROOT)}: {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
