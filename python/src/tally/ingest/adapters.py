"""Adapters that turn accounting exports into :class:`SourceRecord` lists.

Each adapter knows the column names common in its kind of export and how to turn its
amount columns into Tally's sign convention (negative = money out):

- ``gl``: general-ledger detail for a bank or card account (QuickBooks "Transaction
  Detail by Account", Xero "Account Transactions"). ``Debit`` to the cash account is
  money in, ``Credit`` is money out, so amount = debit - credit. A single signed
  ``Amount`` column is used as-is.
- ``bills``: accounts-payable bills. Amounts are positive amounts owed, so they are
  negated. The matching date is the paid date, else the due date, else the bill date.
- ``receipts``: card receipts or an expense report. Positive amounts are spend and are
  negated; a negative amount is a refund.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from tally.ingest.csvio import IngestError, RowError, Table, parse_date, read_table
from tally.models.money import Money, MoneyParseError, parse_minor_units, validate_currency
from tally.models.records import RecordKind, SourceRecord

ID_COLS = [
    "entry id", "transaction id", "journal id", "bill id", "receipt id", "expense id",
    "id", "record id",
]  # fmt: skip
DATE_COLS = ["date", "transaction date", "txn date", "posting date", "posted date"]
VENDOR_COLS = ["name", "vendor", "payee", "contact", "counterparty", "merchant"]
MEMO_COLS = ["memo", "description", "memo/description", "details", "note"]
REF_COLS = ["reference", "ref", "ref no.", "num", "no.", "check no.", "invoice number"]
CATEGORY_COLS = ["category", "split", "expense account", "account code"]
ACCOUNT_COLS = ["account", "account name", "bank account"]
CURRENCY_COLS = ["currency", "currency code"]
SKIP_STATUSES = {"void", "voided", "deleted", "draft"}


@dataclass(frozen=True)
class AdapterOptions:
    """Options shared by all adapters."""

    currency: str = "USD"
    date_format: str | None = None
    encoding: str = "utf-8"
    delimiter: str = ","
    strict: bool = True


@dataclass
class IngestResult:
    source: str
    path: str
    adapter: str
    fingerprint: str
    records: list[SourceRecord] = field(default_factory=list)
    errors: list[RowError] = field(default_factory=list)
    skipped: list[RowError] = field(default_factory=list)


def file_fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _cell(cells: dict[str, str], col: str | None) -> str:
    return cells.get(col, "").strip() if col else ""


def _is_total_row(first_cell: str, date_text: str, date_format: str | None) -> bool:
    """Report footers ("Total for Checking") put text where the date belongs."""
    if not first_cell.lower().startswith("total"):
        return False
    if not date_text:
        return True
    try:
        parse_date(date_text, date_format)
    except ValueError:
        return True
    return False


def _parse_amount(text: str, currency: str) -> int:
    return parse_minor_units(text, currency) if text else 0


class _IdAllocator:
    """Gives every record a unique id: the file's id column when present, else the row.

    Ledger exports repeat an entry id on every line of a split entry; the second and later
    lines get ``/2``, ``/3`` suffixes in file order.
    """

    def __init__(self, source: str) -> None:
        self.source = source
        self.seen: Counter[str] = Counter()

    def allocate(self, raw_id: str, row: int) -> str:
        base = raw_id or f"row{row}"
        self.seen[base] += 1
        n = self.seen[base]
        return f"{self.source}:{base}" if n == 1 else f"{self.source}:{base}/{n}"


def _common(table: Table) -> dict[str, str | None]:
    return {
        "id": table.find(ID_COLS),
        "memo": table.find(MEMO_COLS),
        "category": table.find(CATEGORY_COLS),
        "account": table.find(ACCOUNT_COLS),
        "currency": table.find(CURRENCY_COLS),
    }


def _finish(result: IngestResult, options: AdapterOptions) -> IngestResult:
    if result.errors and options.strict:
        raise IngestError(
            result.path,
            f"{len(result.errors)} row(s) could not be read; fix them or pass "
            "--allow-row-errors to skip them",
            result.errors,
        )
    return result


def _run(
    *,
    path: Path,
    source: str,
    adapter: str,
    kind: RecordKind,
    options: AdapterOptions,
    required_any: list[list[str]],
    date_cols: list[str],
    vendor_cols: list[str],
    ref_cols: list[str],
    parse_row: Callable[[Table, dict[str, str], int, str], tuple[int, object]],
) -> IngestResult:
    table = read_table(
        path, required_any=required_any, encoding=options.encoding, delimiter=options.delimiter
    )
    result = IngestResult(source, str(path), adapter, file_fingerprint(path))
    cols = _common(table)
    # Columns that can supply the matching date, in priority order; per row the first
    # non-empty one wins (an unpaid bill falls back from paid date to due date).
    date_col_list = [c for c in (table.find([a]) for a in date_cols) if c]
    vendor_col = table.find(vendor_cols)
    ref_col = table.find(ref_cols)
    ids = _IdAllocator(source)
    default_currency = validate_currency(options.currency)
    for row, cells in table.rows:
        first = next((v for v in cells.values() if v), "")
        date_text = next((_cell(cells, c) for c in date_col_list if _cell(cells, c)), "")
        if _is_total_row(first, date_text, options.date_format):
            result.skipped.append(RowError(row, "total row skipped"))
            continue
        try:
            currency = (
                validate_currency(_cell(cells, cols["currency"]))
                if _cell(cells, cols["currency"])
                else default_currency
            )
            amount, extra = parse_row(table, cells, row, currency)
            if extra == "skip":
                result.skipped.append(RowError(row, "row skipped by status"))
                continue
            record_date = parse_date(date_text, options.date_format)
            vendor = _cell(cells, vendor_col)
            if not vendor:
                raise ValueError("vendor/name is empty")
            extras = extra if isinstance(extra, dict) else {}
            result.records.append(
                SourceRecord(
                    source=source,
                    record_id=ids.allocate(_cell(cells, cols["id"]), row),
                    kind=kind,
                    date=record_date,
                    amount=Money(amount=amount, currency=currency),
                    vendor=vendor,
                    reference=_cell(cells, ref_col) or None,
                    memo=_cell(cells, cols["memo"]) or None,
                    category=_cell(cells, cols["category"]) or None,
                    account=_cell(cells, cols["account"]) or None,
                    row=row,
                    extra={str(k): str(v) for k, v in extras.items()},
                )
            )
        except (ValueError, MoneyParseError) as exc:
            result.errors.append(RowError(row, str(exc)))
    return _finish(result, options)


def load_gl(path: Path, source: str = "gl", options: AdapterOptions | None = None) -> IngestResult:
    """General-ledger detail export for a bank or card account."""
    opts = options or AdapterOptions()

    def parse_row(
        table: Table, cells: dict[str, str], _row: int, currency: str
    ) -> tuple[int, object]:
        debit_col, credit_col = (
            table.find(["debit", "debit amount"]),
            table.find(["credit", "credit amount"]),
        )
        amount_col = table.find(["amount", "net amount"])
        if debit_col or credit_col:
            debit = _parse_amount(_cell(cells, debit_col), currency)
            credit = _parse_amount(_cell(cells, credit_col), currency)
            if debit and credit:
                raise ValueError("both debit and credit are set; expected one per line")
            if not _cell(cells, debit_col) and not _cell(cells, credit_col):
                raise ValueError("debit and credit are both empty")
            return debit - credit, None
        text = _cell(cells, amount_col)
        if not text:
            raise ValueError("amount is empty")
        return parse_minor_units(text, currency), None

    return _run(
        path=path,
        source=source,
        adapter="gl",
        kind=RecordKind.GL,
        options=opts,
        required_any=[DATE_COLS, VENDOR_COLS, ["debit", "credit", "amount", "net amount"]],
        date_cols=DATE_COLS,
        vendor_cols=VENDOR_COLS,
        ref_cols=REF_COLS,
        parse_row=parse_row,
    )


BILL_DATE_ORDER = [
    "paid date",
    "payment date",
    "date paid",
    "due date",
    "bill date",
    "invoice date",
    "date",
]


def load_bills(
    path: Path, source: str = "bills", options: AdapterOptions | None = None
) -> IngestResult:
    """Accounts-payable bills. Positive amounts owed become negative (money out)."""
    opts = options or AdapterOptions()

    def parse_row(
        table: Table, cells: dict[str, str], _row: int, currency: str
    ) -> tuple[int, object]:
        status = _cell(cells, table.find(["status", "bill status"])).lower()
        if status in SKIP_STATUSES:
            return 0, "skip"
        text = _cell(cells, table.find(["amount", "total", "amount due", "bill amount"]))
        if not text:
            raise ValueError("amount is empty")
        extra = {
            k: _cell(cells, table.find([k]))
            for k in ("bill date", "due date", "paid date", "status")
            if _cell(cells, table.find([k]))
        }
        return -parse_minor_units(text, currency), extra

    return _run(
        path=path,
        source=source,
        adapter="bills",
        kind=RecordKind.BILL,
        options=opts,
        required_any=[
            BILL_DATE_ORDER,
            ["vendor", "payee", "supplier", "name"],
            ["amount", "total", "amount due", "bill amount"],
        ],
        date_cols=BILL_DATE_ORDER,
        vendor_cols=["vendor", "payee", "supplier", "name"],
        ref_cols=["invoice number", "invoice no", "invoice #", "bill number", "reference", "ref"],
        parse_row=parse_row,
    )


def load_receipts(
    path: Path, source: str = "receipts", options: AdapterOptions | None = None
) -> IngestResult:
    """Card receipts or expense-report lines. Positive spend becomes negative."""
    opts = options or AdapterOptions()

    def parse_row(
        table: Table, cells: dict[str, str], _row: int, currency: str
    ) -> tuple[int, object]:
        text = _cell(cells, table.find(["amount", "total", "amount spent"]))
        if not text:
            raise ValueError("amount is empty")
        extra = {
            k: _cell(cells, table.find([k]))
            for k in ("employee", "card last 4")
            if _cell(cells, table.find([k]))
        }
        return -parse_minor_units(text, currency), extra

    return _run(
        path=path,
        source=source,
        adapter="receipts",
        kind=RecordKind.RECEIPT,
        options=opts,
        required_any=[
            ["date", "transaction date", "purchase date"],
            ["merchant", "vendor", "merchant name", "payee"],
            ["amount", "total", "amount spent"],
        ],
        date_cols=["date", "transaction date", "purchase date"],
        vendor_cols=["merchant", "merchant name", "vendor", "payee"],
        ref_cols=["receipt number", "reference", "ref"],
        parse_row=parse_row,
    )
