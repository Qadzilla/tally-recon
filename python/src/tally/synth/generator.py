"""Seeded synthetic books with planted problems and a ground-truth file.

Given a bank snapshot (sandbox data), ``generate`` produces what a company's own systems
would hold for the same period: a general-ledger export, an accounts-payable bills export
and a card-receipts export. It then plants known problems in those files and anomalous
charges in the bank data, and writes down exactly what it planted.

Everything is driven by ``random.Random(f"tally-synth:{seed}:{difficulty}")``, so the
same snapshot, seed and difficulty always produce byte-identical files.
"""

from __future__ import annotations

import csv
import io
import json
import random
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from tally.models.money import format_minor_units
from tally.models.records import BankTransaction
from tally.rho.models import Transaction
from tally.snapshot import Snapshot, save_snapshot
from tally.synth.variants import make_variant

GROUND_TRUTH_SCHEMA = "1.0"

BILL_TYPES = frozenset({"ach_debit", "wire_out", "international_wire_out", "check_payment"})
RECEIPT_TYPES = frozenset({"card_debit", "card_refund"})
TRANSFER_TYPES = frozenset(
    {
        "internal_transfer",
        "credit_repayment",
        "credit_repayment_refund",
        "savings_deposit",
        "savings_withdrawal",
        "rewards_cashback_redemption",
    }
)

RECON_PROBLEMS = (
    "missing_in_books",
    "missing_in_bank",
    "amount_mismatch",
    "date_shift",
    "vendor_variant",
    "duplicate_entry",
    "split_payment",
    "batched_entry",
)
ANOMALIES = (
    "amount_spike",
    "new_vendor",
    "duplicate_charge",
    "unusual_timing",
    "round_number",
    "subscription_price_change",
)

# Fictional vendors for planted first-time charges. None appear in the sandbox data.
NEW_VENDOR_NAMES = (
    "Brightline Analytics", "Quarry Data Labs", "Halcyon Robotics Supply",
    "Northwind Fixtures", "Saltmarsh Consulting", "Tessellate Design Studio",
    "Parallax Event Group", "Oriel Security Partners",
)  # fmt: skip


@dataclass(frozen=True)
class Difficulty:
    name: str
    rate_scale: int  # multiplies the base planting rates
    date_shift: tuple[int, int]
    variant_level: int
    mismatch_bps: tuple[int, int]
    receipt_missing_permille: int
    anomaly_count: int
    spike_multiple_pct: tuple[int, int]
    price_change_pct: tuple[int, int]
    new_vendor_cents: tuple[int, int]
    duplicate_gap_days: int


DIFFICULTIES: dict[str, Difficulty] = {
    "easy": Difficulty(
        name="easy", rate_scale=1, date_shift=(1, 2), variant_level=1, mismatch_bps=(20, 100),
        receipt_missing_permille=30, anomaly_count=3, spike_multiple_pct=(600, 900),
        price_change_pct=(35, 50), new_vendor_cents=(500000, 1500000), duplicate_gap_days=0,
    ),
    "medium": Difficulty(
        name="medium", rate_scale=2, date_shift=(1, 4), variant_level=2, mismatch_bps=(50, 200),
        receipt_missing_permille=60, anomaly_count=3, spike_multiple_pct=(350, 600),
        price_change_pct=(15, 30), new_vendor_cents=(200000, 600000), duplicate_gap_days=1,
    ),
    "hard": Difficulty(
        name="hard", rate_scale=3, date_shift=(3, 8), variant_level=3, mismatch_bps=(100, 400),
        receipt_missing_permille=100, anomaly_count=3, spike_multiple_pct=(250, 350),
        price_change_pct=(8, 15), new_vendor_cents=(120000, 250000), duplicate_gap_days=2,
    ),
}  # fmt: skip

# Base planting rates per 1000 eligible GL rows (multiplied by Difficulty.rate_scale).
BASE_RATE_PERMILLE = {
    "missing_in_books": 8,
    "missing_in_bank": 8,
    "amount_mismatch": 8,
    "date_shift": 15,
    "vendor_variant": 25,
    "duplicate_entry": 5,
    "split_payment": 5,
    "batched_entry": 5,
}
MIN_PER_TYPE = 2
# Planted anomalies fall in the last 60 days of the period: alerts are about recent activity.
RECENT_DAYS = 60


@dataclass
class BookRow:
    """One synthetic books row and the bank transactions it truly corresponds to."""

    record_id: str
    date: date
    vendor: str
    amount: int  # signed minor units, Tally convention
    category: str
    memo: str
    account: str
    reference: str
    bank_ids: list[str]
    extra: dict[str, str] = field(default_factory=dict)
    duplicate_of: str | None = None


@dataclass
class SynthOutput:
    snapshot: Snapshot
    gl: list[BookRow]
    bills: list[BookRow]
    receipts: list[BookRow]
    ground_truth: dict[str, Any]


_TYPE_CATEGORIES: tuple[tuple[frozenset[str], str], ...] = (
    (frozenset({"ach_credit", "wire_in", "international_wire_in", "check_deposit"}), "Revenue"),
    (TRANSFER_TYPES, "Transfers"),
)
_TYPE_WORD_CATEGORIES = (
    ("fee", "Bank Fees"),
    ("interest", "Interest Income"),
    ("rewards", "Rewards"),
)
_VENDOR_KEYWORDS = (
    (("ads", "semrush"), "Advertising"),
    (("payroll", "gusto", "justworks"), "Payroll & Benefits"),
    (("wework", "rent"), "Rent"),
    (("llp", "legal"), "Legal"),
    (("bookkeeping", "pilot"), "Accounting"),
    (("air", "airline", "hotel", "marriott", "hilton", "uber", "lyft"), "Travel"),
    (("grille", "nobu", "coffee", "restaurant"), "Meals"),
)


def _category(t: BankTransaction) -> str:
    """Synthetic books category. Independent of Tally's categorizer on purpose."""
    kind = t.transaction_type
    name = t.counterparty.lower()
    found = next((cat for types, cat in _TYPE_CATEGORIES if kind in types), None)
    found = found or next((cat for word, cat in _TYPE_WORD_CATEGORIES if word in kind), None)
    found = found or next(
        (cat for words, cat in _VENDOR_KEYWORDS if any(w in name for w in words)), None
    )
    if found:
        return found
    return "Software & Services" if kind in RECEIPT_TYPES else "Vendors"


def _uuid(rng: random.Random) -> str:
    return str(uuid.UUID(int=rng.getrandbits(128), version=4))


def _count(kind: str, eligible: int, diff: Difficulty) -> int:
    return max(MIN_PER_TYPE, round(eligible * BASE_RATE_PERMILLE[kind] * diff.rate_scale / 1000))


class _Generator:
    def __init__(
        self,
        snapshot: Snapshot,
        *,
        seed: int,
        diff: Difficulty,
        start: date,
        end: date,
        tz: ZoneInfo,
    ) -> None:
        self.snapshot = snapshot
        self.seed = seed
        self.diff = diff
        self.start = start
        self.end = end
        self.tz = tz
        self.rng = random.Random(f"tally-synth:{seed}:{diff.name}")  # noqa: S311 - reproducible test data, not security
        self.raw: list[dict[str, Any]] = [t.model_dump(mode="json") for t in snapshot.transactions]
        self.problems: list[dict[str, Any]] = []
        self.anomalies: list[dict[str, Any]] = []
        self.touched: set[str] = set()  # bank ids involved in an anomaly or a problem

    # Bank side --------------------------------------------------------------------

    def bank(self) -> list[BankTransaction]:
        return [BankTransaction.from_rho(Transaction.model_validate(r), self.tz) for r in self.raw]

    def in_period(self, t: BankTransaction) -> bool:
        return t.status == "settled" and self.start <= t.date <= self.end

    def _clone(self, template: dict[str, Any], **changes: Any) -> dict[str, Any]:
        new: dict[str, Any] = json.loads(json.dumps(template))
        new["id"] = _uuid(self.rng)
        new["money_movement_id"] = _uuid(self.rng)
        new["attachments"] = []
        new["lines"] = None
        new.pop("note", None)
        new.update(changes)
        return new

    def _at(self, day: date, hour: int, minute: int) -> str:
        local = datetime(day.year, day.month, day.day, hour, minute, tzinfo=self.tz)
        return local.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _record(self, kind: str, ids: list[str], detail: dict[str, Any]) -> None:
        self.anomalies.append({"type": kind, "transaction_ids": ids, "detail": detail})
        self.touched.update(ids)

    def _late_day(self) -> date:
        return self.end - timedelta(days=RECENT_DAYS) + timedelta(days=self.rng.randint(0, 59))

    def plant_anomalies(self) -> None:
        """Inject or modify bank transactions so each detector has known positives."""
        bank = [t for t in self.bank() if self.in_period(t)]
        cards = sorted(
            (t for t in bank if t.transaction_type == "card_debit"), key=lambda t: (t.date, t.id)
        )
        by_vendor: dict[str, list[BankTransaction]] = defaultdict(list)
        for t in cards:
            by_vendor[t.counterparty].append(t)
        raw_by_id = {r["id"]: r for r in self.raw}
        steady = sorted(v for v, ts in by_vendor.items() if len(ts) >= 6)
        outgoing = sorted(
            (t for t in bank if t.transaction_type in ("ach_debit", "wire_out")),
            key=lambda t: (t.date, t.id),
        )
        self._spikes(steady, by_vendor, raw_by_id)
        self._new_vendors(raw_by_id[cards[-1].id])
        self._duplicates(cards, raw_by_id)
        self._timing(steady, by_vendor, raw_by_id)
        self._round_numbers(outgoing, raw_by_id)
        self._price_changes(by_vendor, raw_by_id)

    def _spikes(
        self,
        steady: list[str],
        by_vendor: dict[str, list[BankTransaction]],
        raw_by_id: dict[str, dict[str, Any]],
    ) -> None:
        """A charge several times the vendor's recent typical (median) amount.

        "Recent" is the 60 days before the spike (or the last six charges for a sparse
        vendor), so a vendor whose spend grows over the year is compared with its current
        level, not last year's.
        """
        for vendor in self.rng.sample(steady, k=min(self.diff.anomaly_count, len(steady))):
            history = by_vendor[vendor]
            day = self._late_day()
            before = [t for t in history if t.date < day]
            recent = [t for t in before if t.date >= day - timedelta(days=RECENT_DAYS)]
            if len(recent) < 4:  # sparse vendor: its last six charges
                recent = before[-6:] or history
            amounts = sorted(abs(t.amount.amount) for t in recent)
            median = amounts[(len(amounts) - 1) // 2]
            multiple = self.rng.randint(*self.diff.spike_multiple_pct)
            new = self._clone(
                raw_by_id[history[-1].id],
                amount={"amount": -(median * multiple // 100), "currency": "USD"},
                initiated_at=self._at(day, 14, 5),
                posted_at=self._at(day, 18, 0),
            )
            self.raw.append(new)
            detail = {"vendor": vendor, "median_cents": median, "multiple_pct": multiple}
            self._record("amount_spike", [new["id"]], detail)

    def _new_vendors(self, template: dict[str, Any]) -> None:
        """A large first charge from a vendor never seen before."""
        for name in self.rng.sample(NEW_VENDOR_NAMES, k=self.diff.anomaly_count):
            day = self._late_day()
            amount = -self.rng.randint(*self.diff.new_vendor_cents)
            new = self._clone(
                template,
                amount={"amount": amount, "currency": "USD"},
                counterparty_name=name,
                bank_description=name.upper()[:22],
                initiated_at=self._at(day, 11, 20),
                posted_at=self._at(day, 16, 0),
            )
            new.pop("counterparty_logo_url", None)
            self.raw.append(new)
            self._record("new_vendor", [new["id"]], {"vendor": name, "amount_cents": amount})

    def _duplicates(
        self, cards: list[BankTransaction], raw_by_id: dict[str, dict[str, Any]]
    ) -> None:
        """The same vendor and amount charged again within a few days, recently."""
        recent = self.end - timedelta(days=RECENT_DAYS)
        candidates = [
            t
            for t in cards
            if t.id not in self.touched and abs(t.amount.amount) >= 2000 and t.date >= recent
        ]
        for orig in self.rng.sample(candidates, k=self.diff.anomaly_count):
            day = orig.date + timedelta(days=self.diff.duplicate_gap_days)
            new = self._clone(
                raw_by_id[orig.id],
                initiated_at=self._at(day, 15, 45),
                posted_at=self._at(day, 19, 0),
            )
            self.raw.append(new)
            detail = {"vendor": orig.counterparty, "amount_cents": orig.amount.amount}
            self._record("duplicate_charge", [orig.id, new["id"]], detail)

    def _timing(
        self,
        steady: list[str],
        by_vendor: dict[str, list[BankTransaction]],
        raw_by_id: dict[str, dict[str, Any]],
    ) -> None:
        """A normal-sized charge on a Sunday at 03:12 local time."""
        for vendor in self.rng.sample(steady, k=self.diff.anomaly_count):
            hist = by_vendor[vendor]
            day = self._late_day()
            while day.weekday() != 6:
                day += timedelta(days=1)
            if day > self.end:
                day -= timedelta(days=7)
            new = self._clone(
                raw_by_id[hist[0].id],
                amount={"amount": hist[len(hist) // 2].amount.amount, "currency": "USD"},
                initiated_at=self._at(day, 3, 12),
                posted_at=self._at(day, 9, 0),
            )
            self.raw.append(new)
            detail = {"vendor": vendor, "local_time": f"{day.isoformat()} 03:12"}
            self._record("unusual_timing", [new["id"]], detail)

    def _round_numbers(
        self, outgoing: list[BankTransaction], raw_by_id: dict[str, dict[str, Any]]
    ) -> None:
        """An exact round-thousands payment to a payee not normally paid round amounts."""
        payees: dict[str, list[BankTransaction]] = defaultdict(list)
        for t in outgoing:
            payees[t.counterparty].append(t)
        eligible = [
            ts[-1]
            for _, ts in sorted(payees.items())
            if not all(abs(t.amount.amount) % 100000 == 0 for t in ts)
        ]
        for orig in self.rng.sample(eligible, k=min(self.diff.anomaly_count, len(eligible))):
            day = self._late_day()
            amount = -self.rng.choice((500000, 1000000, 2500000, 5000000))
            new = self._clone(
                raw_by_id[orig.id],
                amount={"amount": amount, "currency": "USD"},
                initiated_at=self._at(day, 10, 30),
                posted_at=self._at(day, 15, 0),
            )
            self.raw.append(new)
            detail = {"vendor": orig.counterparty, "amount_cents": amount}
            self._record("round_number", [new["id"]], detail)

    def _price_changes(
        self, by_vendor: dict[str, list[BankTransaction]], raw_by_id: dict[str, dict[str, Any]]
    ) -> None:
        """The latest charge of a steady one-per-month subscription changes price.

        Only subscriptions still active (charged in the last 60 days) are eligible.
        """
        recent = self.end - timedelta(days=RECENT_DAYS)
        monthly = []
        for vendor, ts in sorted(by_vendor.items()):
            amounts = {t.amount.amount for t in ts}
            months = {(t.date.year, t.date.month) for t in ts}
            active = ts[-1].date >= recent
            if len(ts) >= 4 and len(amounts) == 1 and len(months) == len(ts) and active:
                monthly.append(vendor)
        for vendor in self.rng.sample(monthly, k=min(self.diff.anomaly_count, len(monthly))):
            last = by_vendor[vendor][-1]
            pct = self.rng.randint(*self.diff.price_change_pct)
            new_amount = last.amount.amount * (100 + pct) // 100
            raw_by_id[last.id]["amount"] = {"amount": new_amount, "currency": "USD"}
            detail = {
                "vendor": vendor,
                "previous_cents": last.amount.amount,
                "new_cents": new_amount,
            }
            self._record("subscription_price_change", [last.id], detail)

    # Books side -------------------------------------------------------------------

    def clean_books(self) -> tuple[list[BookRow], list[BookRow], list[BookRow]]:
        bank = sorted((t for t in self.bank() if self.in_period(t)), key=lambda t: (t.date, t.id))
        gl: list[BookRow] = []
        bills: list[BookRow] = []
        receipts: list[BookRow] = []
        for i, t in enumerate(bank, start=1):
            book_date = t.date
            if t.transaction_type in BILL_TYPES and t.posted_date and self.rng.random() < 0.3:
                book_date = t.posted_date  # some ledgers book ACH on the posting date
            ref = (
                (t.description or "")
                if t.account_type == "checking" and self.rng.random() < 0.5
                else ""
            )
            gl.append(
                BookRow(
                    f"JE-{i:05d}",
                    book_date,
                    t.counterparty,
                    t.amount.amount,
                    _category(t),
                    self._gl_memo(t),
                    t.account_name,
                    ref,
                    [t.id],
                )
            )
            if t.transaction_type in BILL_TYPES:
                bill_day = t.date - timedelta(days=self.rng.randint(7, 30))
                bills.append(
                    BookRow(
                        f"B-{len(bills) + 1:05d}",
                        t.date,
                        t.counterparty,
                        t.amount.amount,
                        _category(t),
                        t.note or "",
                        t.account_name,
                        f"INV-{self.rng.randint(10000, 99999)}",
                        [t.id],
                        {
                            "bill date": bill_day.isoformat(),
                            "due date": (
                                t.date + timedelta(days=self.rng.randint(-2, 3))
                            ).isoformat(),
                        },
                    )
                )
            if t.transaction_type in RECEIPT_TYPES:
                receipts.append(
                    BookRow(
                        f"R-{len(receipts) + 1:05d}",
                        t.date,
                        t.counterparty,
                        t.amount.amount,
                        _category(t),
                        t.note or "",
                        t.card_name or "",
                        "",
                        [t.id],
                        {"employee": t.user_name or ""},
                    )
                )
        return gl, bills, receipts

    def _gl_memo(self, t: BankTransaction) -> str:
        """The note if someone wrote one; otherwise the bank text about half the time.

        Ledgers fed from a bank feed carry the bank description; manual entries do not.
        Leaving it out half the time keeps vendor matching from leaning on it.
        """
        if t.note:
            return t.note
        return (t.description or "") if self.rng.random() < 0.5 else ""

    def _pick(self, rows: list[BookRow], k: int, ok: Callable[[BookRow], bool]) -> list[BookRow]:
        eligible = [
            r for r in rows if len(r.bank_ids) == 1 and r.bank_ids[0] not in self.touched and ok(r)
        ]
        chosen = self.rng.sample(eligible, k=min(k, len(eligible)))
        for r in chosen:
            self.touched.add(r.bank_ids[0])
        return sorted(chosen, key=lambda r: r.record_id)

    def _problem(
        self, kind: str, source: str, bank_ids: list[str], record_ids: list[str], **detail: Any
    ) -> None:
        if "duplicate_of" in detail:
            detail["duplicate_of"] = f"{source}:{detail['duplicate_of']}"
        self.problems.append(
            {
                "type": kind,
                "source": source,
                "bank_ids": sorted(bank_ids),
                "record_ids": sorted(f"{source}:{r}" for r in record_ids),
                "detail": detail,
            }
        )

    def plant_gl(self, gl: list[BookRow]) -> list[BookRow]:
        n = len(gl)
        rows = list(gl)
        vendors = sorted({r.vendor for r in rows})

        for r in self._pick(rows, _count("missing_in_books", n, self.diff), lambda _r: True):
            rows.remove(r)
            self._problem(
                "missing_in_books", "gl", r.bank_ids, [], vendor=r.vendor, amount_cents=r.amount
            )

        for i in range(_count("missing_in_bank", n, self.diff)):
            day = self.start + timedelta(days=self.rng.randint(0, (self.end - self.start).days))
            amount = -self.rng.randint(1500, 250000)
            vendor = self.rng.choice(vendors)
            row = BookRow(
                f"JE-X{i + 1:04d}",
                day,
                vendor,
                amount,
                "Vendors",
                "Entered in books only",
                "Operating Checking",
                "",
                [],
            )
            rows.append(row)
            self._problem(
                "missing_in_bank", "gl", [], [row.record_id], vendor=vendor, amount_cents=amount
            )

        for r in self._pick(
            rows, _count("amount_mismatch", n, self.diff), lambda r: abs(r.amount) >= 5000
        ):
            bps = self.rng.randint(*self.diff.mismatch_bps)
            delta = max(50, abs(r.amount) * bps // 10000) * self.rng.choice((-1, 1))
            old = r.amount
            r.amount = old + delta
            self._problem(
                "amount_mismatch",
                "gl",
                r.bank_ids,
                [r.record_id],
                bank_cents=old,
                book_cents=r.amount,
            )

        for r in self._pick(rows, _count("date_shift", n, self.diff), lambda _r: True):
            days = self.rng.randint(*self.diff.date_shift) * self.rng.choice((-1, 1))
            r.date = r.date + timedelta(days=days)
            self._problem("date_shift", "gl", r.bank_ids, [r.record_id], days=days)

        for r in self._pick(
            rows, _count("vendor_variant", n, self.diff), lambda r: len(r.vendor) >= 4
        ):
            variant = make_variant(r.vendor, self.diff.variant_level, self.rng)
            self._problem(
                "vendor_variant",
                "gl",
                r.bank_ids,
                [r.record_id],
                original=r.vendor,
                variant=variant,
            )
            r.vendor = variant

        for i, r in enumerate(
            self._pick(rows, _count("duplicate_entry", n, self.diff), lambda _r: True)
        ):
            dup = BookRow(
                f"JE-D{i + 1:04d}",
                r.date,
                r.vendor,
                r.amount,
                r.category,
                r.memo,
                r.account,
                r.reference,
                [],
                duplicate_of=r.record_id,
            )
            rows.append(dup)
            self._problem(
                "duplicate_entry", "gl", r.bank_ids, [dup.record_id], duplicate_of=r.record_id
            )

        for r in self._pick(
            rows, _count("split_payment", n, self.diff), lambda r: abs(r.amount) >= 10000
        ):
            parts = self.rng.choice((2, 3))
            total = abs(r.amount)
            cuts = sorted(self.rng.sample(range(1000, total - 1000), k=parts - 1))
            pieces = [b - a for a, b in zip([0, *cuts], [*cuts, total], strict=True)]
            sign = -1 if r.amount < 0 else 1
            rows.remove(r)
            new_ids = []
            for j, piece in enumerate(pieces, start=1):
                row = BookRow(
                    f"{r.record_id}-S{j}",
                    r.date,
                    r.vendor,
                    sign * piece,
                    r.category,
                    r.memo,
                    r.account,
                    r.reference,
                    list(r.bank_ids),
                )
                rows.append(row)
                new_ids.append(row.record_id)
            self._problem("split_payment", "gl", r.bank_ids, new_ids, parts=parts)

        self._plant_batches(rows, _count("batched_entry", n, self.diff))
        return sorted(rows, key=lambda r: (r.date, r.record_id))

    def _plant_batches(self, rows: list[BookRow], k: int) -> None:
        groups: dict[str, list[BookRow]] = defaultdict(list)
        for r in rows:
            if (
                len(r.bank_ids) == 1
                and r.bank_ids[0] not in self.touched
                and r.amount < 0
                and r.category not in ("Transfers", "Revenue")
            ):
                groups[r.vendor].append(r)
        windows: list[list[BookRow]] = []
        for vendor in sorted(groups):
            seq = sorted(groups[vendor], key=lambda r: (r.date, r.record_id))
            for i in range(len(seq) - 2):
                size = self.rng.choice((2, 3))
                win = seq[i : i + size]
                if len(win) == size and (win[-1].date - win[0].date).days <= 5:
                    windows.append(win)
        self.rng.shuffle(windows)
        used = 0
        for win in windows:
            if used >= k:
                break
            if any(r.bank_ids[0] in self.touched for r in win):
                continue
            for r in win:
                self.touched.add(r.bank_ids[0])
                rows.remove(r)
            first = win[0]
            batch = BookRow(
                f"{first.record_id}-B",
                win[-1].date,
                first.vendor,
                sum(r.amount for r in win),
                first.category,
                f"Batch of {len(win)} charges",
                first.account,
                "",
                sorted(b for r in win for b in r.bank_ids),
            )
            rows.append(batch)
            self._problem("batched_entry", "gl", batch.bank_ids, [batch.record_id], parts=len(win))
            used += 1

    def plant_bills(self, bills: list[BookRow]) -> list[BookRow]:
        rows = list(bills)
        n = len(rows)
        for r in self._pick(rows, max(1, n * 2 * self.diff.rate_scale // 100), lambda _r: True):
            rows.remove(r)
            self._problem(
                "missing_in_books", "bills", r.bank_ids, [], vendor=r.vendor, amount_cents=r.amount
            )
        for r in self._pick(
            rows, max(1, n * 3 * self.diff.rate_scale // 100), lambda r: abs(r.amount) >= 10000
        ):
            fee = self.rng.randint(1500, 4500)
            old = r.amount
            r.amount = old + fee  # the bill excludes the wire fee the bank charged
            self._problem(
                "amount_mismatch",
                "bills",
                r.bank_ids,
                [r.record_id],
                bank_cents=old,
                book_cents=r.amount,
            )
        return sorted(rows, key=lambda r: (r.date, r.record_id))

    def plant_receipts(self, receipts: list[BookRow]) -> list[BookRow]:
        rows = list(receipts)
        n = len(rows)
        for r in self._pick(
            rows, max(MIN_PER_TYPE, n * self.diff.receipt_missing_permille // 1000), lambda _r: True
        ):
            rows.remove(r)
            self._problem(
                "missing_in_books",
                "receipts",
                r.bank_ids,
                [],
                vendor=r.vendor,
                amount_cents=r.amount,
            )
        for r in self._pick(
            rows, _count("vendor_variant", n, self.diff), lambda r: len(r.vendor) >= 4
        ):
            variant = make_variant(r.vendor, self.diff.variant_level, self.rng)
            self._problem(
                "vendor_variant",
                "receipts",
                r.bank_ids,
                [r.record_id],
                original=r.vendor,
                variant=variant,
            )
            r.vendor = variant
        return sorted(rows, key=lambda r: (r.date, r.record_id))


def _expected(rows: list[BookRow], covered: list[str], source: str) -> dict[str, Any]:
    links: dict[tuple[str, ...], list[str]] = defaultdict(list)
    unmatched_records = []
    for r in rows:
        if r.bank_ids:
            links[tuple(sorted(r.bank_ids))].append(f"{source}:{r.record_id}")
        else:
            unmatched_records.append(f"{source}:{r.record_id}")
    linked_bank = {b for key in links for b in key}
    return {
        "expected_links": [
            {"bank_ids": list(k), "record_ids": sorted(v)} for k, v in sorted(links.items())
        ],
        "expected_unmatched_bank": sorted(b for b in covered if b not in linked_bank),
        "expected_unmatched_records": sorted(unmatched_records),
        "duplicates": [
            {"record_id": f"{source}:{r.record_id}", "duplicate_of": f"{source}:{r.duplicate_of}"}
            for r in sorted(rows, key=lambda r: r.record_id)
            if r.duplicate_of
        ],
    }


def generate(
    snapshot: Snapshot,
    *,
    seed: int,
    difficulty: str = "medium",
    start: date = date(2025, 12, 1),
    end: date = date(2026, 11, 30),
    timezone: str = "America/New_York",
) -> SynthOutput:
    """Build synthetic books for ``snapshot`` with planted problems and anomalies."""
    if difficulty not in DIFFICULTIES:
        raise ValueError(f"unknown difficulty {difficulty!r}; choose easy, medium or hard")
    if end < start:
        raise ValueError("end must not be before start")
    tz = ZoneInfo(timezone)
    gen = _Generator(
        snapshot, seed=seed, diff=DIFFICULTIES[difficulty], start=start, end=end, tz=tz
    )
    gen.plant_anomalies()
    gl, bills, receipts = gen.clean_books()
    gl = gen.plant_gl(gl)
    bills = gen.plant_bills(bills)
    receipts = gen.plant_receipts(receipts)

    new_snapshot = Snapshot(
        source=f"{snapshot.source} + synth(seed={seed}, difficulty={difficulty})",
        fetched_at=snapshot.fetched_at,
        business=snapshot.business,
        accounts=snapshot.accounts,
        transactions=[Transaction.model_validate(r) for r in gen.raw],
    )
    period_bank = sorted((t for t in gen.bank() if gen.in_period(t)), key=lambda t: t.id)
    covered = {
        "gl": [t.id for t in period_bank],
        "bills": [t.id for t in period_bank if t.transaction_type in BILL_TYPES],
        "receipts": [t.id for t in period_bank if t.transaction_type in RECEIPT_TYPES],
    }
    sources = {"gl": gl, "bills": bills, "receipts": receipts}
    expected = {name: _expected(rows, covered[name], name) for name, rows in sources.items()}
    for name, exp in expected.items():
        exp["covered_bank_count"] = len(covered[name])
    truth: dict[str, Any] = {
        "schema_version": GROUND_TRUTH_SCHEMA,
        "seed": seed,
        "difficulty": difficulty,
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "timezone": timezone,
        "sources": expected,
        "problems": sorted(
            gen.problems, key=lambda p: (p["type"], p["source"], p["bank_ids"], p["record_ids"])
        ),
        "anomalies": sorted(gen.anomalies, key=lambda a: (a["type"], a["transaction_ids"])),
    }
    return SynthOutput(new_snapshot, gl, bills, receipts, truth)


def _money(cents: int) -> str:
    return format_minor_units(cents, "USD", grouping=False, symbol=False)


def _csv(header: list[str], rows: list[list[str]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue()


def render_gl(rows: list[BookRow]) -> str:
    out = []
    for r in rows:
        debit = _money(r.amount) if r.amount > 0 else ""
        credit = _money(-r.amount) if r.amount < 0 else ""
        if r.amount == 0:
            debit = "0.00"
        out.append(
            [
                r.record_id,
                r.date.strftime("%m/%d/%Y"),
                r.vendor,
                r.memo,
                r.account,
                r.category,
                r.reference,
                debit,
                credit,
            ]
        )
    return _csv(
        [
            "Entry ID",
            "Date",
            "Name",
            "Memo/Description",
            "Account",
            "Split",
            "Num",
            "Debit",
            "Credit",
        ],
        out,
    )


def render_bills(rows: list[BookRow]) -> str:
    out = [
        [
            r.record_id,
            r.vendor,
            r.reference,
            r.extra.get("bill date", ""),
            r.extra.get("due date", ""),
            r.date.isoformat(),
            _money(-r.amount),
            r.category,
            "paid",
            r.memo,
        ]
        for r in rows
    ]
    return _csv(
        [
            "Bill ID",
            "Vendor",
            "Invoice Number",
            "Bill Date",
            "Due Date",
            "Paid Date",
            "Amount",
            "Category",
            "Status",
            "Memo",
        ],
        out,
    )


def render_receipts(rows: list[BookRow]) -> str:
    out = [
        [
            r.record_id,
            r.date.isoformat(),
            r.vendor,
            _money(-r.amount),
            r.extra.get("employee", ""),
            r.category,
            r.account,
            r.memo,
        ]
        for r in rows
    ]
    return _csv(
        ["Receipt ID", "Date", "Merchant", "Amount", "Employee", "Category", "Card", "Memo"], out
    )


def write_output(out: SynthOutput, directory: Path) -> dict[str, Path]:
    """Write snapshot, CSVs and ground truth. Returns the written paths by role."""
    directory.mkdir(parents=True, exist_ok=True)
    paths = {
        "snapshot": directory / "snapshot.json",
        "gl": directory / "gl.csv",
        "bills": directory / "bills.csv",
        "receipts": directory / "receipts.csv",
        "ground_truth": directory / "ground_truth.json",
    }
    save_snapshot(out.snapshot, paths["snapshot"])
    paths["gl"].write_text(render_gl(out.gl), encoding="utf-8")
    paths["bills"].write_text(render_bills(out.bills), encoding="utf-8")
    paths["receipts"].write_text(render_receipts(out.receipts), encoding="utf-8")
    paths["ground_truth"].write_text(
        json.dumps(out.ground_truth, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    return paths
