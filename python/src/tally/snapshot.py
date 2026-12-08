"""Bank snapshots: what ``tally fetch`` saves and what every other command reads.

A snapshot is the business profile, accounts and transactions as Rho returned them, in
one versioned JSON file (optionally gzipped). Keeping raw Rho shapes means a snapshot can
be re-validated against the models at any time.
"""

from __future__ import annotations

import gzip
import io
import json
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict

from tally.models.records import BankTransaction
from tally.rho.client import RhoClient
from tally.rho.models import Account, Business, Transaction

SNAPSHOT_SCHEMA_VERSION = "1.0"
BUNDLED_SANDBOX = "sandbox_snapshot.json.gz"


class SnapshotError(ValueError):
    """The snapshot file is missing, unreadable or has an unsupported version."""


class Snapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: str = SNAPSHOT_SCHEMA_VERSION
    source: str
    fetched_at: str
    business: Business
    accounts: list[Account]
    transactions: list[Transaction]

    def bank_transactions(self, tz: ZoneInfo) -> list[BankTransaction]:
        return [BankTransaction.from_rho(t, tz) for t in self.transactions]

    def to_json(self) -> str:
        data = self.model_dump(mode="json")
        return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def fetch_snapshot(client: RhoClient, *, source: str, now: datetime | None = None) -> Snapshot:
    """Read business, accounts and every transaction through the read-only client."""
    stamp = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return Snapshot(
        source=source,
        fetched_at=stamp,
        business=client.get_business(),
        accounts=client.list_accounts(),
        transactions=list(client.iter_transactions()),
    )


def _gzip(payload: bytes) -> bytes:
    """Gzip with a fixed header: no file name, mtime 0, OS "unknown".

    ``gzip.compress`` fills the header's OS byte differently across Python versions and
    platforms; ``GzipFile`` with these arguments writes the same header everywhere, so
    saving the same snapshot twice gives the same bytes.
    """
    buffer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buffer, mtime=0) as gz:
        gz.write(payload)
    return buffer.getvalue()


def save_snapshot(snapshot: Snapshot, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = snapshot.to_json().encode("utf-8")
    if path.suffix == ".gz":
        path.write_bytes(_gzip(payload))
    else:
        path.write_bytes(payload)


def _parse(raw: bytes, origin: str) -> Snapshot:
    try:
        data: Any = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SnapshotError(f"{origin}: not a JSON snapshot ({exc})") from None
    if not isinstance(data, dict) or data.get("schema_version") != SNAPSHOT_SCHEMA_VERSION:
        raise SnapshotError(f"{origin}: unsupported snapshot schema_version")
    return Snapshot.model_validate(data)


def load_snapshot(path: Path) -> Snapshot:
    if not path.exists():
        raise SnapshotError(f"{path}: no snapshot found; run `tally fetch` or `tally demo`")
    raw = path.read_bytes()
    if path.suffix == ".gz":
        raw = gzip.decompress(raw)
    return _parse(raw, str(path))


def load_bundled_sandbox() -> Snapshot:
    """The sandbox snapshot shipped inside the package (built from fixtures)."""
    raw = resources.files("tally.data").joinpath(BUNDLED_SANDBOX).read_bytes()
    return _parse(gzip.decompress(raw), f"tally.data/{BUNDLED_SANDBOX}")
