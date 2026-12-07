"""Generic adapter driven by a YAML column-mapping file.

Example::

    version: 1
    kind: generic            # gl | bill | receipt | generic (label only)
    currency: USD            # used when no currency column is mapped
    date: {column: "Txn Date", format: "%d/%m/%Y"}
    amount: {column: "Amount", sign: as_is}   # or negate
    # or: amount: {debit_column: "Money In", credit_column: "Money Out"}
    vendor: {column: "Payee"}
    id: {column: "Id"}                # optional
    reference: {column: "Ref"}        # optional
    memo: {column: "Notes"}           # optional
    category: {column: "Category"}    # optional
    account: {column: "Account"}      # optional
    currency_column: "Ccy"            # optional
    decimal_separator: ","            # optional; "1.234,56" style amounts
    skip_if: {column: "Status", values: ["void"]}  # optional

With ``debit_column``/``credit_column`` the amount is debit minus credit (debit = money in).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from tally.ingest.adapters import AdapterOptions, IngestResult, _IdAllocator, file_fingerprint
from tally.ingest.csvio import IngestError, RowError, normalize_header, parse_date, read_table
from tally.models.money import Money, MoneyParseError, parse_minor_units, validate_currency
from tally.models.records import RecordKind, SourceRecord


class MappingError(ValueError):
    """The mapping file is invalid. The message names the file and the field."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ColumnRef(_Strict):
    column: Annotated[str, Field(min_length=1)]


class DateRef(ColumnRef):
    format: str | None = None


class AmountRef(_Strict):
    column: str | None = None
    sign: Literal["as_is", "negate"] = "as_is"
    debit_column: str | None = None
    credit_column: str | None = None

    @model_validator(mode="after")
    def _one_style(self) -> AmountRef:
        single = self.column is not None
        split = self.debit_column is not None or self.credit_column is not None
        if single == split:
            raise ValueError("provide either 'column' or both 'debit_column' and 'credit_column'")
        if split and (self.debit_column is None or self.credit_column is None):
            raise ValueError("'debit_column' and 'credit_column' must be given together")
        if split and self.sign != "as_is":
            raise ValueError("'sign' only applies to a single 'column'")
        return self


class SkipIf(_Strict):
    column: str
    values: list[str]


class ColumnMapping(_Strict):
    version: Literal[1]
    kind: Literal["gl", "bill", "receipt", "generic"] = "generic"
    currency: str = "USD"
    decimal_separator: Literal[".", ","] = "."
    delimiter: Annotated[str, Field(min_length=1, max_length=1)] = ","
    encoding: str = "utf-8"
    date: DateRef
    amount: AmountRef
    vendor: ColumnRef
    id: ColumnRef | None = None
    reference: ColumnRef | None = None
    memo: ColumnRef | None = None
    category: ColumnRef | None = None
    account: ColumnRef | None = None
    currency_column: str | None = None
    skip_if: SkipIf | None = None

    def columns(self) -> list[tuple[str, str]]:
        """(field path, column) pairs for every mapped column."""
        out: list[tuple[str, str]] = [
            ("date.column", self.date.column),
            ("vendor.column", self.vendor.column),
        ]
        if self.amount.column:
            out.append(("amount.column", self.amount.column))
        if self.amount.debit_column and self.amount.credit_column:
            out += [
                ("amount.debit_column", self.amount.debit_column),
                ("amount.credit_column", self.amount.credit_column),
            ]
        for name in ("id", "reference", "memo", "category", "account"):
            ref = getattr(self, name)
            if ref is not None:
                out.append((f"{name}.column", ref.column))
        if self.currency_column:
            out.append(("currency_column", self.currency_column))
        if self.skip_if:
            out.append(("skip_if.column", self.skip_if.column))
        return out


def load_mapping(path: Path) -> ColumnMapping:
    """Read and validate a mapping file; errors name the file and each bad field."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise MappingError(f"{path}: not valid YAML: {exc}") from None
    if not isinstance(data, dict):
        raise MappingError(f"{path}: expected a mapping (key: value pairs) at the top level")
    try:
        mapping = ColumnMapping.model_validate(data)
        validate_currency(mapping.currency)
    except ValidationError as exc:
        lines = []
        for err in exc.errors():
            loc = ".".join(str(p) for p in err["loc"]) or "(top level)"
            msg = err["msg"].removeprefix("Value error, ")
            if err["type"] == "extra_forbidden":
                msg = "unknown key"
            elif err["type"] == "missing":
                msg = "required"
            lines.append(f"  {loc}: {msg}")
        raise MappingError(f"{path}: invalid column mapping\n" + "\n".join(lines)) from None
    except ValueError as exc:
        raise MappingError(f"{path}: currency: {exc}") from None
    return mapping


CellGetter = Callable[[dict[str, str], str | None], str]
AmountParser = Callable[[str, str], int]


def _row_amount(
    mapping: ColumnMapping,
    cells: dict[str, str],
    currency: str,
    cell: CellGetter,
    amount_of: AmountParser,
) -> int:
    """Signed amount for one row: single column (optionally negated) or debit - credit."""
    if mapping.amount.column:
        text = cell(cells, mapping.amount.column)
        if not text:
            raise ValueError("amount is empty")
        amount = amount_of(text, currency)
        return -amount if mapping.amount.sign == "negate" else amount
    debit_text = cell(cells, mapping.amount.debit_column)
    credit_text = cell(cells, mapping.amount.credit_column)
    if not debit_text and not credit_text:
        raise ValueError("debit and credit are both empty")
    debit = amount_of(debit_text, currency) if debit_text else 0
    credit = amount_of(credit_text, currency) if credit_text else 0
    if debit and credit:
        raise ValueError("both debit and credit are set; expected one per line")
    return debit - credit


def load_generic(
    path: Path,
    mapping: ColumnMapping,
    source: str = "generic",
    options: AdapterOptions | None = None,
) -> IngestResult:
    """Ingest ``path`` using ``mapping``. Mapped columns must exist in the file."""
    opts = options or AdapterOptions(
        currency=mapping.currency, encoding=mapping.encoding, delimiter=mapping.delimiter
    )
    required = [[col] for _, col in mapping.columns()]
    try:
        table = read_table(
            path, required_any=required, encoding=opts.encoding, delimiter=opts.delimiter
        )
    except IngestError as exc:
        if "could not find a header row" in str(exc):
            missing = [f"{fld} -> {col!r}" for fld, col in mapping.columns()]
            raise IngestError(
                str(path), "mapped columns not found in the file: " + ", ".join(missing)
            ) from None
        raise
    result = IngestResult(source, str(path), "generic", file_fingerprint(path))
    ids = _IdAllocator(source)
    kind = {"gl": RecordKind.GL, "bill": RecordKind.BILL, "receipt": RecordKind.RECEIPT}.get(
        mapping.kind, RecordKind.GENERIC
    )

    def cell(cells: dict[str, str], column: str | None) -> str:
        return cells.get(normalize_header(column), "").strip() if column else ""

    def amount_of(text: str, currency: str) -> int:
        if mapping.decimal_separator == ",":
            # "1.234,56" -> "1,234.56": swap the separators, then parse strictly.
            text = text.replace(".", "\x00").replace(",", ".").replace("\x00", ",")
        return parse_minor_units(text, currency)

    def opt(cells: dict[str, str], ref: ColumnRef | None) -> str | None:
        return cell(cells, ref.column if ref else None) or None

    skip_values = {v.strip().lower() for v in mapping.skip_if.values} if mapping.skip_if else set()
    for row, cells in table.rows:
        try:
            if mapping.skip_if and cell(cells, mapping.skip_if.column).lower() in skip_values:
                result.skipped.append(RowError(row, "row skipped by skip_if"))
                continue
            currency = validate_currency(cell(cells, mapping.currency_column) or mapping.currency)
            amount = _row_amount(mapping, cells, currency, cell, amount_of)
            vendor = cell(cells, mapping.vendor.column)
            if not vendor:
                raise ValueError("vendor is empty")
            result.records.append(
                SourceRecord(
                    source=source,
                    record_id=ids.allocate(opt(cells, mapping.id) or "", row),
                    kind=kind,
                    date=parse_date(cell(cells, mapping.date.column), mapping.date.format),
                    amount=Money(amount=amount, currency=currency),
                    vendor=vendor,
                    reference=opt(cells, mapping.reference),
                    memo=opt(cells, mapping.memo),
                    category=opt(cells, mapping.category),
                    account=opt(cells, mapping.account),
                    row=row,
                )
            )
        except (ValueError, MoneyParseError) as exc:
            result.errors.append(RowError(row, str(exc)))
    if result.errors and opts.strict:
        raise IngestError(
            str(path),
            f"{len(result.errors)} row(s) could not be read; fix them or pass --allow-row-errors",
            result.errors,
        )
    return result
