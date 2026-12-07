"""CSV reading shared by every adapter: encoding, header detection, row errors."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

MAX_ERRORS_SHOWN = 20
HEADER_SEARCH_ROWS = 20


@dataclass(frozen=True)
class RowError:
    row: int
    message: str

    def __str__(self) -> str:
        return f"row {self.row}: {self.message}"


class IngestError(ValueError):
    """A file could not be ingested. ``errors`` lists row-level problems, if any."""

    def __init__(self, path: str, message: str, errors: Iterable[RowError] = ()) -> None:
        self.path = path
        self.errors = list(errors)
        lines = [f"{path}: {message}"]
        for err in self.errors[:MAX_ERRORS_SHOWN]:
            lines.append(f"  {err}")
        if len(self.errors) > MAX_ERRORS_SHOWN:
            lines.append(f"  ... and {len(self.errors) - MAX_ERRORS_SHOWN} more")
        super().__init__("\n".join(lines))


def normalize_header(name: str) -> str:
    return re.sub(r"\s+", " ", name.replace("﻿", "").strip().lower())


@dataclass
class Table:
    """A parsed CSV: normalized headers and rows keyed by them, with line numbers."""

    path: str
    headers: list[str]
    rows: list[tuple[int, dict[str, str]]] = field(default_factory=list)

    def find(self, aliases: Iterable[str]) -> str | None:
        """Return the first header matching any alias (case-insensitive)."""
        wanted = [normalize_header(a) for a in aliases]
        for alias in wanted:
            if alias in self.headers:
                return alias
        return None


def read_text(path: Path, encoding: str = "utf-8") -> str:
    data = path.read_bytes()
    try:
        # utf-8-sig strips a byte-order mark that Excel adds.
        return data.decode("utf-8-sig" if encoding.lower() in ("utf-8", "utf8") else encoding)
    except UnicodeDecodeError as exc:
        raise IngestError(
            str(path),
            f"file is not valid {encoding} (byte {exc.start}). Re-export as UTF-8 or pass "
            "the file's encoding, for example --encoding cp1252.",
        ) from None
    except LookupError:
        raise IngestError(str(path), f"unknown encoding {encoding!r}") from None


def read_table(
    path: Path,
    *,
    required_any: list[list[str]],
    encoding: str = "utf-8",
    delimiter: str = ",",
) -> Table:
    """Parse ``path`` and locate the header row.

    Accounting exports often start with title lines ("Acme Corp", "General Ledger", a
    blank line). The header is the first row, within the first 20, that contains at least
    one alias from every group in ``required_any``.
    """
    text = read_text(path, encoding)
    if not text.strip():
        raise IngestError(str(path), "file is empty")
    try:
        all_rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True))
    except csv.Error as exc:
        raise IngestError(str(path), f"malformed CSV: {exc}") from None
    header_idx = None
    for idx, row in enumerate(all_rows[:HEADER_SEARCH_ROWS]):
        names = {normalize_header(c) for c in row}
        if all(any(normalize_header(a) in names for a in group) for group in required_any):
            header_idx = idx
            break
    if header_idx is None:
        expected = "; ".join(" or ".join(repr(a) for a in group) for group in required_any)
        first = all_rows[0] if all_rows else []
        raise IngestError(
            str(path),
            f"could not find a header row with columns: {expected}. "
            f"First row was: {', '.join(first)[:200]}",
        )
    headers = [normalize_header(h) for h in all_rows[header_idx]]
    dupes = sorted({h for h in headers if h and headers.count(h) > 1})
    if dupes:
        raise IngestError(str(path), f"duplicate column names: {', '.join(dupes)}")
    table = Table(path=str(path), headers=headers)
    for offset, raw in enumerate(all_rows[header_idx + 1 :], start=header_idx + 2):
        if not any(cell.strip() for cell in raw):
            continue
        if len(raw) > len(headers) and any(c.strip() for c in raw[len(headers) :]):
            raise IngestError(
                str(path), f"row {offset} has {len(raw)} cells but the header has {len(headers)}"
            )
        cells = {h: (raw[i].strip() if i < len(raw) else "") for i, h in enumerate(headers) if h}
        table.rows.append((offset, cells))
    return table


DATE_FORMATS_AUTO = ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d")


def parse_date(value: str, fmt: str | None = None) -> date:
    """Parse a date. ``fmt=None`` accepts ISO (2026-11-30, with optional time) or US m/d/Y.

    Day-first formats (d/m/Y) are ambiguous with US exports, so they must be named
    explicitly with ``fmt``.
    """
    text = value.strip()
    if not text:
        raise ValueError("date is empty")
    if fmt:
        return datetime.strptime(text, fmt).date()  # noqa: DTZ007 - a calendar date, no time zone
    if re.match(r"^\d{4}-\d{2}-\d{2}[T ]", text):
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    for candidate in DATE_FORMATS_AUTO:
        try:
            return datetime.strptime(text, candidate).date()  # noqa: DTZ007 - calendar date
        except ValueError:
            continue
    raise ValueError(f"unrecognized date {value!r}; expected YYYY-MM-DD or MM/DD/YYYY")
