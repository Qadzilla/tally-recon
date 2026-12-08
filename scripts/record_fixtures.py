"""Record sandbox responses into fixtures/rho/cassettes/ using Tally's own client.

Usage (from the repo root):  uv --project python run python scripts/record_fixtures.py

Calls only the sandbox, only GET routes on the allow-list. Cassettes are scrubbed and
refused if anything token-like remains. Re-recording changes fixtures; review the diff.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

import httpx

from tally.rho.client import BASE_URLS, RhoAPIError, RhoClient, RhoEnvironment
from tally.rho.recording import RecordingTransport
from tally.rho.redact import Token

OUT = Path(__file__).resolve().parent.parent / "fixtures" / "rho" / "cassettes"
BASE = BASE_URLS[RhoEnvironment.SANDBOX]


def record(name: str, action: Callable[[RhoClient], object]) -> None:
    transport = RecordingTransport(httpx.HTTPTransport(), httpx.URL(BASE).path)
    with RhoClient(Token("sandbox"), transport=transport, requests_per_minute=40) as client:
        try:
            action(client)
        except RhoAPIError as exc:  # error cassettes are expected to raise
            print(f"{name}: recorded error {exc.status}")
    transport.save(OUT / f"{name}.json")
    print(f"{name}: {len(transport.interactions)} interactions")


def main() -> int:
    record("business", lambda c: c.get_business())
    record("accounts", lambda c: c.list_accounts())
    record("account_detail", lambda c: c.get_account("30000000-0000-4000-8000-000000000002"))
    record("transactions", lambda c: list(c.iter_transactions()))
    record(
        "transaction_detail", lambda c: c.get_transaction("019f2000-0000-7000-8000-000000003008")
    )
    record("statements", lambda c: list(c.iter_statements()))
    record("bills", lambda c: list(c.iter_bills()))
    record("counterparties", lambda c: list(c.iter_counterparties()))
    record("expenses", lambda c: list(c.iter_expenses()))
    record(
        "error_account_not_found", lambda c: c.get_account("00000000-0000-4000-8000-000000000999")
    )
    record("error_bad_page_size", lambda c: c.get_json("/transactions", {"page_size": 0}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
