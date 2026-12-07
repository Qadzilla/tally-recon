"""Record/replay transports and the recorded sandbox fixtures."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from tally.rho.client import BASE_URLS, RhoClient, RhoEnvironment, RhoNotFoundError
from tally.rho.recording import CassetteError, Interaction, RecordingTransport, ReplayTransport
from tally.rho.redact import Token, contains_token_like
from tests.conftest import CASSETTES, FakeClock, fake_secret

BASE_PATH = httpx.URL(BASE_URLS[RhoEnvironment.SANDBOX]).path


def replay_client(clock: FakeClock, *names: str) -> tuple[RhoClient, ReplayTransport]:
    transport = ReplayTransport.from_files([CASSETTES / f"{n}.json" for n in names], BASE_PATH)
    return RhoClient(
        Token("sandbox"), transport=transport, clock=clock, requests_per_minute=10_000
    ), transport


def test_replay_all_transactions(fake_clock: FakeClock) -> None:
    client, transport = replay_client(fake_clock, "transactions")
    txns = list(client.iter_transactions())
    assert len(txns) == 2140
    assert len({t.id for t in txns}) == 2140
    assert len(transport.requests) == 22
    # No request carried anything but GET.
    assert {r.method for r in transport.requests} == {"GET"}


def test_replay_resources(fake_clock: FakeClock) -> None:
    client, _ = replay_client(
        fake_clock,
        "business",
        "accounts",
        "account_detail",
        "transaction_detail",
        "statements",
        "bills",
        "counterparties",
        "expenses",
    )
    assert client.get_business().legal_name == "Acme Corporation"
    accounts = client.list_accounts()
    assert accounts
    assert all(isinstance(a.balance.amount, int) for a in accounts)
    assert client.get_account("30000000-0000-4000-8000-000000000002").balance.amount == 876138
    assert client.get_transaction("019f2000-0000-7000-8000-000000003008").status == "pending"
    assert len(list(client.iter_statements())) == 33
    assert len(list(client.iter_bills())) > 20
    assert list(client.iter_counterparties())
    assert list(client.iter_expenses())


def test_replay_errors(fake_clock: FakeClock) -> None:
    client, _ = replay_client(fake_clock, "error_account_not_found", "error_bad_page_size")
    with pytest.raises(RhoNotFoundError) as info:
        client.get_account("00000000-0000-4000-8000-000000000999")
    assert info.value.title == "account not found"
    with pytest.raises(Exception, match="page_size must be between 1 and 100"):
        client.get_json("/transactions", {"page_size": 0})


def test_replay_unknown_request_raises(fake_clock: FakeClock) -> None:
    client, _ = replay_client(fake_clock, "business")
    with pytest.raises(CassetteError, match="no recorded interaction"):
        client.list_accounts()


def test_fixtures_contain_no_secrets() -> None:
    files = sorted(CASSETTES.glob("*.json"))
    assert files
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert not contains_token_like(text), f
        assert "Authorization" not in text, f
        assert "X-Goog-Signature=[REDACTED]" in text or "X-Goog-Signature" not in text, f


def test_recording_scrubs_and_refuses_secrets(tmp_path: Path, fake_clock: FakeClock) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/business"):
            return httpx.Response(
                200,
                json={
                    "id": "b",
                    "legal_name": "A",
                    "url": "https://x/y?X-Goog-"
                    + fake_secret("Signature=", "abcdef0123456789abcdef"),
                },
            )
        return httpx.Response(
            200,
            json={
                "accounts": [],
                "page": {"next_page_token": None},
                "leak": fake_secret("rhobat_", "abcdefgh12345678"),
            },
        )

    rec = RecordingTransport(httpx.MockTransport(handler), BASE_PATH)
    client = RhoClient(
        Token(fake_secret("rhobat_", "realtokenvalue123456")), transport=rec, clock=fake_clock
    )
    client.get_business()
    out = tmp_path / "c.json"
    rec.save(out)
    saved = out.read_text()
    assert "abcdef0123456789abcdef" not in saved
    assert fake_secret("rhobat_", "realtokenvalue123456") not in saved
    # Response bodies are scrubbed, so even a leaked token in a body is redacted.
    client.list_accounts()
    rec.save(out)
    assert fake_secret("rhobat_", "abcdefgh12345678") not in out.read_text()
    data = json.loads(out.read_text())
    assert data["interactions"][0]["request"]["path"] == "/business"


def test_save_refuses_token_like_content(tmp_path: Path) -> None:
    rec = RecordingTransport(httpx.MockTransport(lambda _r: httpx.Response(200)), BASE_PATH)
    rec.interactions.append(
        Interaction(
            "GET", "/x", [], 200, "text/plain", "Bearer " + fake_secret("abcdef", "ghijkl123")
        )
    )
    with pytest.raises(CassetteError, match="token-like"):
        rec.save(tmp_path / "bad.json")
    assert not (tmp_path / "bad.json").exists()


def test_cassette_schema_version_checked(tmp_path: Path) -> None:
    p = tmp_path / "old.json"
    p.write_text(json.dumps({"schema_version": "0.1", "interactions": []}))
    with pytest.raises(CassetteError, match="schema_version"):
        ReplayTransport.from_files([p], BASE_PATH)


def test_replay_text_body(tmp_path: Path, fake_clock: FakeClock) -> None:
    p = tmp_path / "t.json"
    p.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "interactions": [
                    {
                        "request": {"method": "GET", "path": "/business", "params": []},
                        "response": {
                            "status": 404,
                            "content_type": "text/plain",
                            "headers": {},
                            "body": "404 page not found",
                        },
                    }
                ],
            }
        )
    )
    client = RhoClient(
        Token("x"), transport=ReplayTransport.from_files([p], BASE_PATH), clock=fake_clock
    )
    with pytest.raises(RhoNotFoundError):
        client.get_business()
