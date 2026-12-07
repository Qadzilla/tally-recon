"""File adapters: normalize accounting exports into :class:`SourceRecord` lists."""

from __future__ import annotations

from pathlib import Path

from tally.ingest.adapters import (
    AdapterOptions,
    IngestResult,
    load_bills,
    load_gl,
    load_receipts,
)
from tally.ingest.csvio import IngestError, RowError
from tally.ingest.mapping import ColumnMapping, MappingError, load_generic, load_mapping

ADAPTERS = ("gl", "bills", "receipts", "generic")


def load_source(
    name: str,
    path: Path,
    adapter: str,
    *,
    mapping_path: Path | None = None,
    options: AdapterOptions | None = None,
) -> IngestResult:
    """Load one source file with the named adapter."""
    if adapter == "gl":
        return load_gl(path, name, options)
    if adapter == "bills":
        return load_bills(path, name, options)
    if adapter == "receipts":
        return load_receipts(path, name, options)
    if adapter == "generic":
        if mapping_path is None:
            raise MappingError(f"source {name!r}: the generic adapter needs a mapping file")
        return load_generic(path, load_mapping(mapping_path), name, options)
    raise ValueError(f"unknown adapter {adapter!r}; choose one of: {', '.join(ADAPTERS)}")


__all__ = [
    "ADAPTERS",
    "AdapterOptions",
    "ColumnMapping",
    "IngestError",
    "IngestResult",
    "MappingError",
    "RowError",
    "load_bills",
    "load_generic",
    "load_gl",
    "load_mapping",
    "load_receipts",
    "load_source",
]
