"""Snapshots: save/load round trips, errors, and the bundled sandbox file."""

from __future__ import annotations

import gzip
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from tally.rho.client import BASE_URLS, RhoClient, RhoEnvironment
from tally.rho.recording import ReplayTransport
from tally.rho.redact import Token
from tally.snapshot import (
    BUNDLED_SANDBOX,
    SnapshotError,
    fetch_snapshot,
    load_bundled_sandbox,
    load_snapshot,
    save_snapshot,
)

from .conftest import CASSETTES

RECORDED_AT = datetime(2026, 12, 7, 23, 46, 0, tzinfo=UTC)


def test_bundled_snapshot_is_rebuilt_exactly_from_the_cassettes(tmp_path: Path) -> None:
    """The shipped file must be what the client produces from the recorded fixtures."""
    base = httpx.URL(BASE_URLS[RhoEnvironment.SANDBOX]).path
    names = ("business.json", "accounts.json", "transactions.json")
    transport = ReplayTransport.from_files([CASSETTES / n for n in names], base)
    with RhoClient(Token("sandbox"), transport=transport, requests_per_minute=100_000) as client:
        snap = fetch_snapshot(client, source="rho-sandbox (recorded fixtures)", now=RECORDED_AT)
    out = tmp_path / BUNDLED_SANDBOX
    save_snapshot(snap, out)
    bundled = resources.files("tally.data").joinpath(BUNDLED_SANDBOX).read_bytes()
    # Compare the content, not the compressed bytes: the deflate stream depends on the
    # zlib build, which differs between platforms. The header is checked separately.
    assert gzip.decompress(out.read_bytes()) == gzip.decompress(bundled)
    assert out.read_bytes()[:10] == bundled[:10]


def test_gzip_header_is_fixed_and_saving_is_deterministic(tmp_path: Path) -> None:
    snap = load_bundled_sandbox()
    first, second = tmp_path / "a.json.gz", tmp_path / "b.json.gz"
    save_snapshot(snap, first)
    save_snapshot(snap, second)
    data = first.read_bytes()
    assert data == second.read_bytes()
    # magic, deflate, no flags (so no file name), mtime 0, no extra flags, OS 255.
    assert data[:10] == b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x02\xff"


def test_bundled_snapshot_profile() -> None:
    snap = load_bundled_sandbox()
    assert snap.fetched_at == "2026-12-07T23:46:00Z"
    assert len(snap.transactions) == 2140
    assert len({t.id for t in snap.transactions}) == 2140
    bank = snap.bank_transactions(ZoneInfo("America/New_York"))
    assert all(isinstance(t.amount.amount, int) for t in bank)


@pytest.mark.parametrize("name", ["snap.json", "snap.json.gz"])
def test_round_trip(tmp_path: Path, name: str) -> None:
    snap = load_bundled_sandbox()
    path = tmp_path / "nested" / name
    save_snapshot(snap, path)
    assert load_snapshot(path) == snap


def test_missing_file_has_a_helpful_message(tmp_path: Path) -> None:
    with pytest.raises(SnapshotError, match="tally fetch"):
        load_snapshot(tmp_path / "nope.json")


def test_not_json(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_bytes(b"\xff\xfe not json")
    with pytest.raises(SnapshotError, match="not a JSON snapshot"):
        load_snapshot(path)


@pytest.mark.parametrize("body", [b"[]", b'{"schema_version": "9.9"}', b"{}"])
def test_unsupported_version(tmp_path: Path, body: bytes) -> None:
    path = tmp_path / "old.json.gz"
    path.write_bytes(gzip.compress(body))
    with pytest.raises(SnapshotError, match="unsupported snapshot schema_version"):
        load_snapshot(path)
