from __future__ import annotations

import csv
import time
from datetime import date
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tally.ingest import (
    AdapterOptions,
    IngestError,
    MappingError,
    load_bills,
    load_generic,
    load_gl,
    load_mapping,
    load_receipts,
    load_source,
)
from tally.ingest.csvio import parse_date
from tally.models.money import Money, format_minor_units
from tally.models.records import RecordKind
from tests.conftest import FIXTURES

CSV = FIXTURES / "csv"


def write(tmp_path: Path, name: str, text: str, encoding: str = "utf-8") -> Path:
    p = tmp_path / name
    p.write_bytes(text.encode(encoding))
    return p


# Sample files -------------------------------------------------------------------------


def test_quickbooks_gl_sample() -> None:
    r = load_gl(CSV / "quickbooks_gl.csv")
    assert [x.amount.amount for x in r.records] == [-125000, 1200000, -8450, 41200]
    assert r.records[2].vendor == "Café Lumière"
    assert r.records[2].reference == "1043"
    assert r.records[0].category == "Software"
    assert r.records[0].record_id == "gl:row6"
    assert all(x.kind is RecordKind.GL for x in r.records)
    assert [str(e) for e in r.skipped] == ["row 11: total row skipped"]
    assert len(r.fingerprint) == 64


def test_xero_gl_signed_amount_and_currency_column() -> None:
    r = load_gl(CSV / "xero_gl.csv", "xero")
    assert r.records[2].amount == Money(amount=-30000, currency="JPY")
    assert r.records[2].vendor == "東京サプライ株式会社"
    assert r.records[0].reference == "INV-77"


def test_bills_sample() -> None:
    r = load_bills(CSV / "bills.csv")
    ids = [x.record_id for x in r.records]
    assert ids == ["bills:B-1", "bills:B-2", "bills:B-4"]  # B-3 is void
    b1, b2, _ = r.records
    assert b1.amount.amount == -850000
    assert b1.date == date(2026, 11, 18)  # paid date wins
    assert b2.date == date(2026, 11, 5)  # unpaid: falls back to due date
    assert b1.reference == "COO-881"
    assert b1.extra["status"] == "paid"


def test_receipts_sample_refund_is_positive() -> None:
    r = load_receipts(CSV / "receipts.csv")
    assert [x.amount.amount for x in r.records] == [-2340, -41275, 41200]
    assert r.records[0].extra == {"employee": "Elena Ruiz", "card last 4": "4407"}


def test_generic_sample_with_mapping() -> None:
    m = load_mapping(CSV / "bank_export.mapping.yaml")
    r = load_generic(CSV / "bank_export.csv", m, "bank")
    assert [(x.date, x.amount.amount) for x in r.records] == [
        (date(2026, 11, 3), -125000),
        (date(2026, 11, 4), 1200000),
    ]
    assert len(r.skipped) == 1


def test_load_source_dispatch(tmp_path: Path) -> None:
    assert load_source("gl", CSV / "quickbooks_gl.csv", "gl").records
    assert load_source("b", CSV / "bills.csv", "bills").records
    assert load_source("r", CSV / "receipts.csv", "receipts").records
    assert load_source(
        "g", CSV / "bank_export.csv", "generic", mapping_path=CSV / "bank_export.mapping.yaml"
    ).records
    with pytest.raises(MappingError, match="needs a mapping"):
        load_source("g", CSV / "bank_export.csv", "generic")
    with pytest.raises(ValueError, match="unknown adapter"):
        load_source("x", CSV / "bills.csv", "nope")


# Malformed input ----------------------------------------------------------------------


def test_empty_file(tmp_path: Path) -> None:
    with pytest.raises(IngestError, match="empty"):
        load_gl(write(tmp_path, "e.csv", "  \n"))


def test_header_not_found(tmp_path: Path) -> None:
    with pytest.raises(IngestError, match="could not find a header row"):
        load_gl(write(tmp_path, "h.csv", "foo,bar\n1,2\n"))


def test_bad_encoding_suggests_fix(tmp_path: Path) -> None:
    p = write(tmp_path, "enc.csv", "Date,Name,Amount\n2026-01-01,Café,-1.00\n", "cp1252")
    with pytest.raises(IngestError, match="not valid utf-8"):
        load_gl(p)
    r = load_gl(p, options=AdapterOptions(encoding="cp1252"))
    assert r.records[0].vendor == "Café"
    with pytest.raises(IngestError, match="unknown encoding"):
        load_gl(p, options=AdapterOptions(encoding="nope-enc"))


def test_bom_is_stripped(tmp_path: Path) -> None:
    p = write(tmp_path, "bom.csv", "﻿Date,Name,Amount\n2026-01-01,X,-1.00\n")
    assert load_gl(p).records[0].amount.amount == -100


def test_malformed_quotes(tmp_path: Path) -> None:
    with pytest.raises(IngestError, match="malformed CSV"):
        load_gl(write(tmp_path, "q.csv", 'Date,Name,Amount\n2026-01-01,"X,-1.00\n'))


def test_too_many_cells(tmp_path: Path) -> None:
    with pytest.raises(IngestError, match="row 2 has 4 cells"):
        load_gl(write(tmp_path, "c.csv", "Date,Name,Amount\n2026-01-01,X,-1.00,extra\n"))


def test_duplicate_headers(tmp_path: Path) -> None:
    with pytest.raises(IngestError, match="duplicate column names: amount"):
        load_gl(write(tmp_path, "d.csv", "Date,Name,Amount,Amount\n2026-01-01,X,1,2\n"))


def test_row_errors_strict_and_lenient(tmp_path: Path) -> None:
    text = (
        "Date,Name,Debit,Credit\n"
        "2026-01-01,A,10.00,\n"
        "2026-01-02,B,5.00,6.00\n"
        "not-a-date,C,,1.00\n"
        "2026-01-04,,,1.00\n"
        "2026-01-05,E,,\n"
        "2026-01-06,F,,1.005\n"
    )
    p = write(tmp_path, "r.csv", text)
    with pytest.raises(IngestError) as info:
        load_gl(p)
    msg = str(info.value)
    assert "5 row(s) could not be read" in msg
    assert "row 3: both debit and credit" in msg
    assert "row 4: unrecognized date" in msg
    assert "row 5: vendor/name is empty" in msg
    assert "row 6: debit and credit are both empty" in msg
    assert "row 7:" in msg
    assert "decimal places" in msg
    lenient = load_gl(p, options=AdapterOptions(strict=False))
    assert [x.vendor for x in lenient.records] == ["A"]
    assert len(lenient.errors) == 5


def test_many_errors_truncated(tmp_path: Path) -> None:
    rows = "\n".join(f"bad,V{i},1.00" for i in range(30))
    with pytest.raises(IngestError, match="and 10 more"):
        load_gl(write(tmp_path, "m.csv", "Date,Name,Amount\n" + rows + "\n"))


def test_amount_column_empty_and_currency_invalid(tmp_path: Path) -> None:
    p = write(
        tmp_path, "a.csv", "Date,Name,Amount,Currency\n2026-01-01,A,,USD\n2026-01-01,B,1.00,ABC\n"
    )
    r = load_gl(p, options=AdapterOptions(strict=False))
    assert [e.row for e in r.errors] == [2, 3]


def test_bills_and_receipts_missing_amount(tmp_path: Path) -> None:
    b = write(tmp_path, "b.csv", "Vendor,Due Date,Amount\nX,2026-01-01,\n")
    assert load_bills(b, options=AdapterOptions(strict=False)).errors
    r = write(tmp_path, "r.csv", "Date,Merchant,Amount\n2026-01-01,X,\n")
    assert load_receipts(r, options=AdapterOptions(strict=False)).errors


def test_repeated_entry_ids_get_suffixes(tmp_path: Path) -> None:
    p = write(
        tmp_path,
        "s.csv",
        (
            "Entry ID,Date,Name,Amount\nJE-1,2026-01-01,A,-1.00\n"
            "JE-1,2026-01-01,A,-2.00\nJE-2,2026-01-02,B,-3.00\n"
        ),
    )
    assert [x.record_id for x in load_gl(p).records] == ["gl:JE-1", "gl:JE-1/2", "gl:JE-2"]


def test_zero_amount_and_iso_datetime(tmp_path: Path) -> None:
    p = write(tmp_path, "z.csv", "Date,Name,Amount\n2026-01-01T23:30:00Z,A,0.00\n")
    rec = load_gl(p).records[0]
    assert rec.amount.amount == 0
    assert rec.date == date(2026, 1, 1)


# Dates --------------------------------------------------------------------------------


def test_parse_date_formats() -> None:
    assert parse_date("2026-11-30") == date(2026, 11, 30)
    assert parse_date("11/30/2026") == date(2026, 11, 30)
    assert parse_date("2026/11/30") == date(2026, 11, 30)
    assert parse_date("30/11/2026", "%d/%m/%Y") == date(2026, 11, 30)
    for bad in ["", "30/11/2026", "Nov 30"]:
        with pytest.raises(ValueError, match="date"):
            parse_date(bad)


# Mapping validation -------------------------------------------------------------------


HEAD = "version: 1\ndate: {column: d}\n"
VEND = "vendor: {column: v}\n"


@pytest.mark.parametrize(
    ("yaml_text", "expected"),
    [
        ("version: 1\n", "date: required"),
        ("- a\n", "top level"),
        ("version: [", "not valid YAML"),
        ("version: 2\ndate: {column: d}\namount: {column: a}\n" + VEND, "version"),
        (
            HEAD + "amount: {column: a, debit_column: x}\n" + VEND,
            "either 'column'",
        ),
        (
            HEAD + "amount: {debit_column: x}\n" + VEND,
            "must be given together",
        ),
        (
            HEAD + "amount: {debit_column: x, credit_column: y, sign: negate}\n" + VEND,
            "'sign' only",
        ),
        (
            HEAD + "amount: {column: a}\n" + VEND + "colour: red\n",
            "colour: unknown key",
        ),
        (
            HEAD + "currency: ZZZ\namount: {column: a}\n" + VEND,
            "currency",
        ),
    ],
)
def test_mapping_validation_messages(tmp_path: Path, yaml_text: str, expected: str) -> None:
    p = write(tmp_path, "m.yaml", yaml_text)
    with pytest.raises(MappingError) as info:
        load_mapping(p)
    assert expected in str(info.value)
    assert str(p) in str(info.value)


def test_mapping_columns_missing_from_file(tmp_path: Path) -> None:
    m = write(
        tmp_path,
        "m.yaml",
        ("version: 1\ndate: {column: When}\namount: {column: Amt}\nvendor: {column: Who}\n"),
    )
    data = write(tmp_path, "d.csv", "Date,Name,Amount\n2026-01-01,A,1\n")
    with pytest.raises(IngestError, match="mapped columns not found"):
        load_generic(data, load_mapping(m))


def test_mapping_negate_and_row_errors(tmp_path: Path) -> None:
    m = write(
        tmp_path,
        "m.yaml",
        (
            "version: 1\nkind: receipt\ndate: {column: D}\n"
            "amount: {column: A, sign: negate}\nvendor: {column: V}\nid: {column: I}\n"
        ),
    )
    data = write(
        tmp_path,
        "d.csv",
        (
            "I,D,A,V\nx1,2026-01-01,5.00,Shop\nx2,2026-01-02,,Shop\n"
            "x3,2026-01-03,1.00,\nx4,2026-01-04,1,2\n"
        ),
    )
    with pytest.raises(IngestError, match="2 row"):  # x2 (no amount) and x3 (no vendor)
        load_generic(data, load_mapping(m))
    r = load_generic(data, load_mapping(m), options=AdapterOptions(strict=False))
    assert r.records[0].amount.amount == -500
    assert r.records[0].record_id == "generic:x1"
    assert r.records[0].kind is RecordKind.RECEIPT


def test_mapping_debit_credit_errors(tmp_path: Path) -> None:
    m = write(
        tmp_path,
        "m.yaml",
        (
            "version: 1\ndate: {column: D}\n"
            "amount: {debit_column: In, credit_column: Out}\nvendor: {column: V}\n"
        ),
    )
    data = write(tmp_path, "d.csv", "D,In,Out,V\n2026-01-01,,,A\n2026-01-01,1,2,A\n")
    r = load_generic(data, load_mapping(m), options=AdapterOptions(strict=False))
    assert [e.message for e in r.errors] == [
        "debit and credit are both empty",
        "both debit and credit are set; expected one per line",
    ]


# Scale and properties -----------------------------------------------------------------


def test_large_file_is_fast(tmp_path: Path) -> None:
    p = tmp_path / "big.csv"
    with p.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["Date", "Name", "Amount"])
        for i in range(50_000):
            w.writerow(
                [
                    f"2026-{(i % 12) + 1:02d}-{(i % 28) + 1:02d}",
                    f"Vendor {i % 300}",
                    f"-{i % 9999}.{i % 100:02d}",
                ]
            )
    start = time.perf_counter()
    r = load_gl(p)
    elapsed = time.perf_counter() - start
    assert len(r.records) == 50_000
    assert elapsed < 20, f"ingesting 50k rows took {elapsed:.1f}s"


vendor_text = st.text(
    alphabet=st.characters(
        blacklist_categories=("Cs", "Cc", "Zl", "Zp"), blacklist_characters='"\r\n'
    ),
    min_size=1,
    max_size=30,
).filter(lambda s: s.strip() and not s.strip().lower().startswith("total"))


@settings(max_examples=60, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    rows=st.lists(
        st.tuples(
            st.dates(min_value=date(2000, 1, 1), max_value=date(2099, 12, 31)),
            vendor_text,
            st.integers(-(10**11), 10**11),
        ),
        min_size=1,
        max_size=40,
    )
)
def test_round_trip_preserves_amounts_dates_vendors(
    tmp_path: Path, rows: list[tuple[date, str, int]]
) -> None:
    p = tmp_path / "rt.csv"
    with p.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["Date", "Name", "Amount"])
        for d, v, a in rows:
            w.writerow([d.isoformat(), v, format_minor_units(a, "USD", symbol=False)])
    recs = load_gl(p).records
    assert [(r.date, r.vendor, r.amount.amount) for r in recs] == [
        (d, v.strip(), a) for d, v, a in rows
    ]
