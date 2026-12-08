"""Bank statement exports (CSV) as bank transactions: the bank side without an API.

``tally import`` reads a statement downloaded from a bank's website and merges it into
the workspace snapshot, so every page works on it as it does on data fetched from Rho.

Layouts, recognised from the header row:

- ``bofa_deposit``: Bank of America checking or savings. A summary block (beginning
  balance, total credits and debits, ending balance), a blank line, then
  ``Date,Description,Amount,Running Bal.``. The beginning-balance row has no amount and is
  skipped; the ending balance becomes the account balance.
- ``bofa_card``: Bank of America credit card, ``Posted Date,Reference Number,Payee,
  Address,Amount``. Charges are negative, payments and credits positive.
- ``generic``: any header with a date column, a description column, and either an amount
  column or separate debit and credit columns. Debits are made negative.

Each row becomes a settled transaction dated at noon in the business time zone (so no
import ever looks like late-night spending). The bank's text is kept as the description;
the counterparty is a cleaned-up name (card prefixes, reference numbers, ACH fields and
store numbers removed), which nicknames in settings can refine.

Importing is idempotent. A transaction's id is a hash of the account and either the
bank's reference number or (date, description, amount, and its position among identical
rows that day), so importing an overlapping or the same file again adds nothing twice.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from tally.models.money import MoneyParseError, parse_minor_units
from tally.rho.models import Account, Business, Transaction
from tally.snapshot import Snapshot, load_snapshot, save_snapshot

if TYPE_CHECKING:
    from tally.workspace import Workspace

SOURCE = "bank-export"
MAX_BYTES = 5_000_000
ACCOUNT_TYPES = ("checking", "savings", "credit_card")

DATE_COLS = ("date", "posted date", "posting date", "transaction date", "trans. date")
DESC_COLS = ("description", "payee", "merchant", "name", "details", "memo")
AMOUNT_COLS = ("amount", "transaction amount")
DEBIT_COLS = ("debit", "withdrawal", "withdrawals", "debit amount")
CREDIT_COLS = ("credit", "deposit", "deposits", "credit amount")
REF_COLS = ("reference number", "reference", "transaction id")


class StatementError(ValueError):
    """The file is not a statement Tally can read; the message says why."""


@dataclass(frozen=True)
class Row:
    date: dt.date
    description: str
    amount_cents: int
    reference: str | None = None


@dataclass
class Statement:
    layout: str
    rows: list[Row]
    ending_balance_cents: int | None = None
    account_type: str = "checking"
    skipped: list[str] = field(default_factory=list)

    @property
    def first_date(self) -> dt.date | None:
        return min((r.date for r in self.rows), default=None)

    @property
    def last_date(self) -> dt.date | None:
        return max((r.date for r in self.rows), default=None)


# -- reading ---------------------------------------------------------------------------


def _date(text: str) -> dt.date:
    s = text.strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y", "%m-%d-%Y"):
        try:
            return dt.datetime.strptime(s, fmt).date()  # noqa: DTZ007 - a calendar date
        except ValueError:
            continue
    raise StatementError(f"not a date: {text!r}")


def _amount(text: str, currency: str) -> int:
    try:
        return parse_minor_units(text, currency)
    except MoneyParseError as exc:
        raise StatementError(str(exc)) from None


def _find(header: list[str], names: tuple[str, ...]) -> int | None:
    lowered = [h.strip().lower() for h in header]
    for name in names:
        if name in lowered:
            return lowered.index(name)
    return None


def read_statement(text: str, *, currency: str = "USD") -> Statement:
    """Parse a statement export. Raises :class:`StatementError` with the reason."""
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise StatementError(f"the file is larger than {MAX_BYTES // 1_000_000} MB")
    lines = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    for i, row in enumerate(lines):
        cells = [c.strip().lower() for c in row]
        if cells[:4] == ["date", "description", "amount", "running bal."]:
            return _bofa_deposit(lines[:i], lines[i + 1 :], currency)
        if cells[:5] == ["posted date", "reference number", "payee", "address", "amount"]:
            return _bofa_card(lines[i + 1 :], currency)
        if (
            _find(row, DATE_COLS) is not None
            and _find(row, DESC_COLS) is not None
            and (
                _find(row, AMOUNT_COLS) is not None
                or (_find(row, DEBIT_COLS) is not None and _find(row, CREDIT_COLS) is not None)
            )
        ):
            return _generic(row, lines[i + 1 :], currency)
    raise StatementError(
        "no header row found: expected Bank of America's checking, savings or credit card "
        "export, or a CSV with date, description and amount (or debit and credit) columns"
    )


def _bofa_deposit(summary: list[list[str]], body: list[list[str]], currency: str) -> Statement:
    ending = None
    for row in summary:
        if row and row[0].strip().lower().startswith("ending balance") and row[-1].strip():
            ending = _amount(row[-1], currency)
    st = Statement("bofa_deposit", [], ending, "checking")
    last_balance = None
    for n, row in enumerate(body, start=1):
        if not any(c.strip() for c in row):
            continue
        if len(row) < 3:
            st.skipped.append(f"row {n}: too few columns")
            continue
        if not row[2].strip():  # "Beginning balance as of ..." carries only a balance
            continue
        st.rows.append(Row(_date(row[0]), row[1].strip(), _amount(row[2], currency)))
        if len(row) > 3 and row[3].strip():
            last_balance = _amount(row[3], currency)
    if st.ending_balance_cents is None:
        st.ending_balance_cents = last_balance
    return st


def _bofa_card(body: list[list[str]], currency: str) -> Statement:
    st = Statement("bofa_card", [], None, "credit_card")
    for n, row in enumerate(body, start=1):
        if not any(c.strip() for c in row):
            continue
        if len(row) < 5:
            st.skipped.append(f"row {n}: too few columns")
            continue
        payee, address = " ".join(row[2].split()), " ".join(row[3].split())
        # The payee ends with the merchant's city, which the Address column repeats.
        if address and payee.upper().endswith(" " + address.upper()):
            payee = payee[: -len(address)].rstrip()
        try:
            st.rows.append(Row(_date(row[0]), payee, _amount(row[4], currency),
                               row[1].strip() or None))  # fmt: skip
        except StatementError as exc:
            st.skipped.append(f"row {n}: {exc}")
    return st


def _generic(header: list[str], body: list[list[str]], currency: str) -> Statement:
    di, si = _find(header, DATE_COLS), _find(header, DESC_COLS)
    ai, ri = _find(header, AMOUNT_COLS), _find(header, REF_COLS)
    debit, credit = _find(header, DEBIT_COLS), _find(header, CREDIT_COLS)
    if di is None or si is None:  # pragma: no cover - checked by the caller
        raise StatementError("no date or description column")
    st = Statement("generic", [])
    for n, row in enumerate(body, start=1):
        if not any(c.strip() for c in row):
            continue

        def cell(i: int | None, row: list[str] = row) -> str:
            return row[i].strip() if i is not None and i < len(row) else ""

        try:
            if ai is not None and cell(ai):
                cents = _amount(cell(ai), currency)
            elif cell(debit):
                cents = -abs(_amount(cell(debit), currency))
            elif cell(credit):
                cents = abs(_amount(cell(credit), currency))
            else:
                st.skipped.append(f"row {n}: no amount")
                continue
            st.rows.append(Row(_date(cell(di)), cell(si), cents, cell(ri) or None))
        except StatementError as exc:
            st.skipped.append(f"row {n}: {exc}")
    return st


# -- what each row is -------------------------------------------------------------------

_PREFIXES = re.compile(
    r"^(?:CHECKCARD|PURCHASE|POS PURCHASE|POS|DEBIT CARD PURCHASE|RECURRING PAYMENT|"
    r"MOBILE PURCHASE)\s+(?:\d{4}\s+)?", re.IGNORECASE)  # fmt: skip
_POS_VENDOR = re.compile(r"^(?:TST|SQ|SP|PP|PAYPAL|DD|GOOGLE|APPLE PAY)\s?\*\s*", re.IGNORECASE)
_ACH_FIELDS = re.compile(r"\s+(?:DES|ID|INDN|CO ID|PPD|WEB|CCD)\s?:.*$", re.IGNORECASE)
_CONFIRMATION = re.compile(r"\s+(?:Conf(?:irmation)?\s?#|Ref\s?#|#\s?\d).*$", re.IGNORECASE)
_ZELLE = re.compile(r"^Zelle (?:payment|transfer) (to|from)\s+(.*)$", re.IGNORECASE)
# Card lines end in noise after the vendor: "NETFLIX.COM 10/04 PURCHASE LOS GATOS CA".
_TAIL = re.compile(r"\s(?:\d{2}/\d{2}\b|PENDING\b|PURCHASE\b|AUTHORIZED ON\b).*$", re.IGNORECASE)


def counterparty(description: str) -> str:
    """A readable name from a bank's description line."""
    text = " ".join(description.split())
    low = text.lower()
    zelle = _ZELLE.match(text)
    if zelle:
        who = re.split(r"\s+for\b|;", _CONFIRMATION.sub("", zelle.group(2)), maxsplit=1)[0]
        who = _title(who.strip(" -,.")) or "Unknown"
        return f"Zelle {zelle.group(1).lower()} {who}"
    if "atm" in low.split() or low.startswith("bkofamerica atm"):
        return "ATM withdrawal" if "withdr" in low else "ATM"
    text = _PREFIXES.sub("", text)
    text = _ACH_FIELDS.sub("", text)
    text = _CONFIRMATION.sub("", text)
    text = _POS_VENDOR.sub("", text)
    text = _TAIL.sub("", text)
    text = re.sub(r"(?<=\w) S\b", "'S", text)  # BofA drops apostrophes: "TRADER JOE S"
    if "*" in text:  # "AMAZON.COM*AB12C AMZN.COM/BILL" -> "AMAZON.COM"
        text = text.split("*", 1)[0] or text.split("*", 1)[1]
    words: list[str] = []
    for word in text.split():
        # Stop at a store number, a reference, a phone number or a long digit run.
        if re.fullmatch(r"#?\d{3,}[\w-]*|\d{3}-\d{3}-\d{4}|[A-Z0-9]{10,}", word) and words:
            break
        words.append(word)
    name = " ".join(words).strip(" -,.") or description.strip()
    return _title(name)


def _title(text: str) -> str:
    """Title case for a shouted name; "BANK OF AMERICA CREDIT CARD Bill Payment" counts."""
    letters = [c for c in text if c.isalpha()]
    upper = sum(c.isupper() for c in letters)
    if text.isupper() or text.islower() or upper >= 0.6 * len(letters):
        text = " ".join(w if any(c.isdigit() for c in w) else w.capitalize()
                        for w in text.lower().split())  # fmt: skip
        text = re.sub(r"\.(Com|Net|Org)\b", lambda m: m.group(0).lower(), text)
    return text


Test = Callable[[str], bool]
# Checked in order for a checking or savings row; the first that matches gives the type.
_OUT_TYPES: tuple[tuple[Test, str], ...] = (
    (lambda s: s.startswith("zelle"), "zelle_out"),
    (lambda s: "fee" in s.split() or "overdraft" in s, "bank_fee"),
    (lambda s: "atm" in s.split() or s.startswith("bkofamerica atm"), "atm_withdrawal"),
    (lambda s: s.startswith(("checkcard", "purchase", "pos", "debit card", "mobile purchase")),
     "card_debit"),
    (lambda s: s.startswith("check "), "check_debit"),
)  # fmt: skip
_IN_TYPES: tuple[tuple[Test, str], ...] = (
    (lambda s: s.startswith("zelle"), "zelle_in"),
    (lambda s: "interest" in s, "savings_interest"),
    (lambda s: "refund" in s or "return" in s, "card_refund"),
)


def _card_payment(low: str) -> bool:
    paying_card = ("credit card" in low and "payment" in low) or "payment to crd" in low
    return paying_card or "applecard" in low or "card services" in low


def transaction_type(description: str, cents: int, account_type: str) -> str:
    """A transaction type from the description, in Rho's vocabulary where one fits.

    Card payments and transfers between your own accounts get the types Tally already
    treats as money movements, not spending, so paying a card bill is not counted twice.
    """
    low = " ".join(description.lower().split())
    if account_type == "credit_card":
        if cents < 0:
            return "card_debit"
        return "credit_repayment" if "payment" in low else "card_refund"
    if _card_payment(low):
        return "credit_repayment" if cents < 0 else "credit_repayment_refund"
    if "transfer to" in low or "transfer from" in low:
        return "internal_transfer"
    table, fallback = (_OUT_TYPES, "ach_debit") if cents < 0 else (_IN_TYPES, "deposit")
    return next((kind for test, kind in table if test(low)), fallback)


# -- merging ---------------------------------------------------------------------------


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "account"


def account_id(name: str) -> str:
    return f"acct-{_slug(name)}"


def transaction_ids(account: str, rows: list[Row]) -> list[str]:
    seen: dict[tuple[dt.date, str, int], int] = {}
    ids = []
    for r in rows:
        if r.reference:
            key = f"{account}|ref|{r.reference}"
        else:
            k = (r.date, " ".join(r.description.split()).lower(), r.amount_cents)
            seen[k] = seen.get(k, 0) + 1
            key = f"{account}|{k[0]}|{k[1]}|{k[2]}|{seen[k]}"
        ids.append("bx-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:20])
    return ids


@dataclass(frozen=True)
class ImportResult:
    layout: str
    account_id: str
    account_name: str
    account_type: str
    rows: int
    added: int
    unchanged: int
    first_date: dt.date | None
    last_date: dt.date | None
    balance_cents: int | None
    skipped: list[str]


def merge(existing: Snapshot | None, st: Statement, *, account_name: str, account_type: str,
          tz: ZoneInfo, owner: str, currency: str = "USD",
          now: dt.datetime | None = None) -> tuple[Snapshot, ImportResult]:  # fmt: skip
    """The snapshot with the statement's rows added (rows already present are left as is)."""
    if account_type not in ACCOUNT_TYPES:
        raise StatementError(f"account type must be one of: {', '.join(ACCOUNT_TYPES)}")
    if existing is not None and not existing.source.startswith(SOURCE):
        raise StatementError(
            "this workspace holds data from another source; import into a workspace of its "
            "own (tally --dir <folder> import ...)"
        )
    aid = account_id(account_name)
    ids = transaction_ids(aid, st.rows)
    current = {t.id: t for t in (existing.transactions if existing else [])}
    added = 0
    for tid, r in zip(ids, st.rows, strict=True):
        if tid in current:
            continue
        at = dt.datetime.combine(r.date, dt.time(12), tzinfo=tz)
        current[tid] = Transaction.model_validate({
            "id": tid, "money_movement_id": tid, "account_id": aid,
            "account_type": account_type, "account_name": account_name,
            "initiated_at": at.isoformat(), "posted_at": at.isoformat(),
            "transaction_type": transaction_type(r.description, r.amount_cents, account_type),
            "status": "settled", "amount": {"amount": r.amount_cents, "currency": currency},
            "counterparty_name": counterparty(r.description), "bank_description": r.description,
            "attachments": [], "lines": None,
        })  # fmt: skip
        added += 1

    accounts = {a.id: a for a in (existing.accounts if existing else [])}
    previous = accounts.get(aid)
    balance = st.ending_balance_cents
    as_of = st.last_date.isoformat() if st.last_date else None
    prior_as_of = getattr(previous, "balance_as_of", None) if previous else None
    if previous is not None and (
        balance is None or (prior_as_of and as_of and prior_as_of > as_of)
    ):
        account = previous  # an older statement never overwrites a newer balance
    else:
        account = Account.model_validate({
            "id": aid, "account_type": account_type, "account_name": account_name,
            "balance": {"amount": balance or 0, "currency": currency},
            "balance_as_of": as_of, "balance_known": balance is not None,
        })  # fmt: skip
    accounts[aid] = account
    stamp = (now or dt.datetime.now(dt.UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    business = existing.business if existing else Business(id="personal", legal_name=owner)
    snapshot = Snapshot(
        source=SOURCE,
        fetched_at=stamp,
        business=business,
        accounts=sorted(accounts.values(), key=lambda a: a.id),
        transactions=sorted(current.values(), key=lambda t: (t.initiated_at, t.id)),
    )
    result = ImportResult(st.layout, aid, account_name, account_type, len(st.rows), added,
                          len(st.rows) - added, st.first_date, st.last_date, balance,
                          st.skipped)  # fmt: skip
    return snapshot, result


# -- into a workspace ------------------------------------------------------------------


def tracked_by_git(root: Path) -> bool:
    """True when ``root`` is inside a git work tree that would not ignore ``.tally/``."""
    git = shutil.which("git")
    if git is None:
        return False
    base = [git, "-C", str(root)]
    inside = subprocess.run([*base, "rev-parse", "--is-inside-work-tree"],  # noqa: S603 - fixed arguments
                            capture_output=True, text=True, check=False)  # fmt: skip
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return False
    probe = ".tally/snapshot.json.gz"
    ignored = subprocess.run([*base, "check-ignore", "-q", probe],  # noqa: S603 - fixed arguments
                             capture_output=True, check=False)  # fmt: skip
    return ignored.returncode != 0


def import_statement(ws: Workspace, text: str, *, account_name: str,
                     account_type: str | None = None, owner: str = "My accounts",
                     timezone: str = "America/New_York",
                     now: dt.datetime | None = None) -> ImportResult:  # fmt: skip
    """Read a statement export and merge it into the workspace snapshot.

    A missing workspace is created with the personal profile. Refused when the workspace
    sits in a git repository that does not ignore ``.tally/``, so bank data cannot be
    committed by accident.
    """
    from tally.settings import Settings, load_settings, save_settings  # noqa: PLC0415
    from tally.workspace import WORKSPACE_DIR, WorkspaceConfig  # noqa: PLC0415

    if tracked_by_git(ws.root):
        raise StatementError(
            f"{ws.root} is inside a git repository that does not ignore {WORKSPACE_DIR}/; "
            "keep bank data in a folder outside any repository (for example ~/Tally)"
        )
    name = " ".join(account_name.split())
    if not name:
        raise StatementError('give the account a name, for example "BofA checking"')
    st = read_statement(text)  # a file that cannot be read leaves no workspace behind
    if not st.rows:
        raise StatementError("the file has no transactions")
    kind = account_type or st.account_type
    if kind not in ACCOUNT_TYPES:
        raise StatementError(f"account type must be one of: {', '.join(ACCOUNT_TYPES)}")
    if not ws.exists():
        ZoneInfo(timezone)
        ws.write_config(WorkspaceConfig(timezone=timezone))
        save_settings(ws, Settings(profile="personal"), change="workspace created by import")
    config = ws.config()
    path = ws.resolve(config.snapshot)
    existing = load_snapshot(path) if path.exists() else None
    if existing is not None and not existing.source.startswith(SOURCE):
        raise StatementError(
            "this workspace holds data from another source; import into a workspace of its "
            "own (tally --dir <folder> import ...)"
        )
    snapshot, result = merge(existing, st, account_name=name, account_type=kind,
                             tz=ZoneInfo(config.timezone), owner=owner, now=now)  # fmt: skip
    save_snapshot(snapshot, path)
    ws.audit.append("statement_imported", {
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "layout": result.layout,
        "account_id": result.account_id, "account_type": result.account_type,
        "rows": result.rows, "added": result.added,
        "first_date": str(result.first_date), "last_date": str(result.last_date),
        "profile": load_settings(ws).profile,
    })  # fmt: skip
    return result
