"""Opaque cursors for list endpoints.

A cursor encodes the offset of the next item, a short fingerprint of the dataset it was
issued for, and a hash of the filters. A cursor reused with other filters is rejected,
and so is a cursor for data that has changed since (a new reconciliation or snapshot),
because offsets into changed data would skip or repeat items. Clients must treat the
cursor as an opaque string; its encoding may change between schema versions.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

CURSOR_VERSION = 1
DEFAULT_LIMIT = 50
MAX_LIMIT = 200


class CursorError(ValueError):
    def __init__(self, message: str, *, stale: bool = False) -> None:
        super().__init__(message)
        self.stale = stale


def _filters_hash(filters: Mapping[str, Any]) -> str:
    text = json.dumps({k: v for k, v in filters.items() if v is not None}, sort_keys=True,
                      default=str)  # fmt: skip
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def encode_cursor(offset: int, version: str, filters: Mapping[str, Any]) -> str:
    payload = {"v": CURSOR_VERSION, "o": offset, "d": version[:16], "f": _filters_hash(filters)}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str | None, version: str, filters: Mapping[str, Any]) -> int:
    if not cursor:
        return 0
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        payload = json.loads(raw)
        offset = payload["o"]
        valid = (isinstance(payload, dict) and payload.get("v") == CURSOR_VERSION
                 and isinstance(offset, int) and offset >= 0)  # fmt: skip
    except (binascii.Error, ValueError, KeyError, TypeError):
        valid = False
    if not valid:
        raise CursorError("invalid cursor")
    if payload.get("f") != _filters_hash(filters):
        raise CursorError("this cursor was issued for different filters")
    if payload.get("d") != version[:16]:
        raise CursorError(
            "the data changed since this cursor was issued; start again without a cursor",
            stale=True,
        )
    return int(offset)


def paginate[T](
    items: Sequence[T], *, cursor: str | None, limit: int, version: str,
    filters: Mapping[str, Any],
) -> tuple[list[T], str | None]:  # fmt: skip
    """One page of ``items`` and the cursor for the next page (None on the last page)."""
    start = decode_cursor(cursor, version, filters)
    end = start + limit
    page = list(items[start:end])
    return page, encode_cursor(end, version, filters) if end < len(items) else None
