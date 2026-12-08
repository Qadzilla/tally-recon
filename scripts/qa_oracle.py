"""Expected answers for the Q&A evaluation, computed independently of Tally's Q&A code.

Usage (repo root):
    uv --project python run python scripts/qa_oracle.py --write   # regenerate
    uv --project python run python scripts/qa_oracle.py --check   # compare, exit 1 on drift

The evaluation runs on the demo workspace (seed 1, medium). This script builds that
workspace with Tally (data generation only), then computes every expected figure from the
raw files on disk with its own small implementation of the documented definitions: it
does not import Tally's tools, metrics, categorizer or answerer. A test runs --check.

Definitions (the same ones docs/qa-eval.md states):
- business dates are America/New_York dates of ``initiated_at``;
- only settled transactions count; spend is negative amounts excluding transfers between
  the company's own accounts; money in is positive amounts with the same exclusion;
- a vendor matches a counterparty whose lowercased name equals it or starts with it
  followed by a space;
- "last month" is the calendar month before the last data date; "last 30 days" is the 30
  days ending on the last data date.
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import re
import sys
import tempfile
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

REPO = Path(__file__).resolve().parents[1]
DATA = REPO / "python" / "src" / "tally" / "data"
QUESTIONS = DATA / "qa_eval.yaml"
EXPECTED = DATA / "qa_eval_expected.json"
TZ = ZoneInfo("America/New_York")
TRANSFER_TYPES = {
    "internal_transfer", "credit_repayment", "credit_repayment_refund", "savings_deposit",
    "savings_withdrawal", "treasury_deposit", "treasury_withdrawal", "treasury_maturity",
    "treasury_sale", "treasury_market_value_adjustment", "rewards_accrual",
}  # fmt: skip
FEE_TYPES = {"wire_fee": "Bank fees", "international_wire_fee": "Bank fees",
             "adjustment_debit": "Adjustments"}  # fmt: skip


def build_workspace(root: Path) -> Path:
    from tally.demo import create_demo  # noqa: PLC0415 - data generation only

    ws = create_demo(root, seed=1, difficulty="medium")
    ws.run()
    return ws.dir


class Oracle:
    def __init__(self, ws_dir: Path) -> None:
        snap = json.loads(gzip.decompress((ws_dir / "snapshot.json.gz").read_bytes()))
        self.accounts = snap["accounts"]
        self.txns = []
        for t in snap["transactions"]:
            at = dt.datetime.fromisoformat(t["initiated_at"].replace("Z", "+00:00"))
            if at.tzinfo is None:
                at = at.replace(tzinfo=dt.UTC)
            self.txns.append({**t, "day": at.astimezone(TZ).date(),
                              "cents": t["amount"]["amount"]})  # fmt: skip
        self.as_of = max(t["day"] for t in self.txns)
        self.truth = json.loads((ws_dir / "demo_ground_truth.json").read_text())
        self.report = json.loads((ws_dir / "reports" / "latest.json").read_text())
        rules = yaml.safe_load((DATA / "category_rules.yaml").read_text())["rules"]
        self.rules = [(r["category"], [k.lower() for k in r["keywords"]]) for r in rules]

    # -- selection ------------------------------------------------------------------
    def period(self, spec: dict[str, Any]) -> tuple[dt.date, dt.date]:
        p = spec.get("period", "all")
        named: dict[str, Callable[[], tuple[dt.date, dt.date]]] = {
            "all": lambda: (min(t["day"] for t in self.txns), self.as_of),
            "last_month": self._last_month,
            "this_month": lambda: (self.as_of.replace(day=1), self.as_of),
            "last_30_days": lambda: (self.as_of - dt.timedelta(days=29), self.as_of),
        }
        if p in named:
            return named[p]()
        if re.fullmatch(r"\d{4}", p):
            return dt.date(int(p), 1, 1), min(dt.date(int(p), 12, 31), self.as_of)
        if re.fullmatch(r"\d{4}-\d{2}", p):
            y, m = map(int, p.split("-"))
            nxt = dt.date(y + m // 12, m % 12 + 1, 1)
            return dt.date(y, m, 1), nxt - dt.timedelta(days=1)
        start, end = p.split("..")
        return dt.date.fromisoformat(start), dt.date.fromisoformat(end)

    def _last_month(self) -> tuple[dt.date, dt.date]:
        end = self.as_of.replace(day=1) - dt.timedelta(days=1)
        return end.replace(day=1), end

    @staticmethod
    def vendor_ok(name: str, vendor: str | None) -> bool:
        if vendor is None:
            return True
        n, v = name.lower().strip(), vendor.lower().strip()
        return n == v or n.startswith(v + " ")

    def category(self, t: dict[str, Any]) -> str:
        if t["transaction_type"] in FEE_TYPES:
            return FEE_TYPES[t["transaction_type"]]
        text = f"{t['counterparty_name'].lower()} | {(t.get('bank_description') or '').lower()}"
        for category, keywords in self.rules:
            for k in keywords:
                if re.search(rf"(?<![\w]){re.escape(k)}(?![\w])", text):
                    return str(category)
        return "Uncategorized"

    def pick(self, spec: dict[str, Any], direction: str) -> list[dict[str, Any]]:
        start, end = self.period(spec)
        out = []
        for t in self.txns:
            if t["status"] != "settled" or not start <= t["day"] <= end:
                continue
            if direction != "any" and (
                t["transaction_type"] in TRANSFER_TYPES or (t["cents"] < 0) != (direction == "out")
            ):
                continue
            if not self.vendor_ok(t["counterparty_name"], spec.get("vendor")):
                continue
            if spec.get("type") and t["transaction_type"] != spec["type"]:
                continue
            if spec.get("category") and self.category(t) != spec["category"]:
                continue
            out.append(t)
        return out

    # -- expectations -----------------------------------------------------------------
    def monthly_net(self, months_back: int) -> int:
        first = self.as_of.replace(day=1)
        for _ in range(months_back):
            first = (first - dt.timedelta(days=1)).replace(day=1)
        nxt = (first + dt.timedelta(days=32)).replace(day=1)
        spec = {"period": f"{first.isoformat()}..{(nxt - dt.timedelta(days=1)).isoformat()}"}
        return sum(t["cents"] for t in self.pick(spec, "any")
                   if t["transaction_type"] not in TRANSFER_TYPES)  # fmt: skip

    def cash(self) -> int:
        return sum(a["balance"]["amount"] for a in self.accounts
                   if a["account_type"] in ("checking", "savings"))  # fmt: skip

    def net_burn(self) -> int:
        total = sum(self.monthly_net(k) for k in (1, 2, 3))
        return abs(total) // 3 if total < 0 else -(total // 3)

    def expect(self, spec: dict[str, Any]) -> dict[str, Any]:  # noqa: PLR0911, PLR0912
        fn = spec["fn"]
        if fn == "refuse":
            return {"kind": "refuse"}
        if fn == "cash":
            return answer([money(self.cash())], cite=False)
        if fn == "net_burn":
            return answer([money(self.net_burn())], cite=False)
        if fn == "runway":
            tenths = self.cash() * 10 // self.net_burn()
            return answer([{"number": f"{tenths // 10}.{tenths % 10}"}], cite=False)
        if fn == "pending":
            pend = [t for t in self.txns if t["status"] == "pending"]
            return answer([money(sum(t["cents"] for t in pend))], [t["id"] for t in pend])
        if fn in ("spend", "money_in"):
            found = self.pick(spec, "out" if fn == "spend" else "in")
            return answer([money(sum(t["cents"] for t in found))], [t["id"] for t in found])
        if fn == "count":
            found = self.pick(spec, spec.get("direction", "out"))
            return answer([{"number": str(len(found))}], [t["id"] for t in found])
        if fn == "average":
            found = self.pick(spec, "out")
            total = abs(sum(t["cents"] for t in found))
            return answer([money(total // len(found))], [t["id"] for t in found])
        if fn == "last_payment":
            found = sorted(self.pick(spec, "out"), key=lambda t: (t["day"], t["id"]))
            last = found[-1]
            return answer([{"date": last["day"].isoformat()}, money(last["cents"])], [last["id"]])
        if fn == "largest":
            found = sorted(self.pick(spec, "out"), key=lambda t: (t["cents"], t["id"]))
            return answer([money(found[0]["cents"])], [found[0]["id"]])
        if fn == "top_vendors":
            groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for t in self.pick(spec, "out"):
                groups[t["counterparty_name"]].append(t)
            ranked = sorted(groups.items(), key=lambda kv: (sum(t["cents"] for t in kv[1]), kv[0]))
            top = ranked[: spec["n"]]
            return answer([money(sum(t["cents"] for t in ts)) for _, ts in top],
                          [t["id"] for _, ts in top for t in ts])  # fmt: skip
        if fn == "by_month":
            months: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for t in self.pick(spec, "out"):
                months[f"{t['day']:%Y-%m}"].append(t)
            return answer([money(sum(t["cents"] for t in ts)) for _, ts in sorted(months.items())],
                          [t["id"] for ts in months.values() for t in ts])  # fmt: skip
        if fn == "planted":
            ids = [i for a in self.truth["anomalies"] if a["type"] == spec["type"]
                   for i in a["transaction_ids"]]  # fmt: skip
            return answer([], ids)
        if fn == "recon":
            return answer([{"number": str(self.recon(spec["field"]))}], cite=False)
        raise ValueError(f"unknown fn {fn!r}")

    def recon(self, field: str) -> int:
        sources = self.report["sources"]
        if field == "needs_review":
            return sum(1 for s in sources for m in s["matches"] if m["status"] == "needs_review")
        if field == "unmatched_bank":
            return sum(len(s["unmatched_bank"]) for s in sources)
        if field == "unmatched_records":
            return sum(len(s["unmatched_records"]) for s in sources)
        return int(self.report["bank"][field])


def money(cents: int) -> dict[str, int]:
    return {"money_cents": abs(cents)}


def answer(figures: list[dict[str, Any]], support: list[str] | None = None,
           *, cite: bool = True) -> dict[str, Any]:  # fmt: skip
    return {"kind": "answer", "figures": figures, "support_ids": sorted(set(support or [])),
            "cite": cite and bool(support)}  # fmt: skip


def compute(ws_dir: Path) -> dict[str, Any]:
    oracle = Oracle(ws_dir)
    questions = yaml.safe_load(QUESTIONS.read_text())["questions"]
    return {
        "version": 1,
        "as_of": oracle.as_of.isoformat(),
        "expected": {q["id"]: oracle.expect(q["truth"]) for q in questions},
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true")
    group.add_argument("--check", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        result = compute(build_workspace(Path(tmp) / "demo"))
    text = json.dumps(result, indent=1, sort_keys=True) + "\n"
    if args.write:
        EXPECTED.write_text(text)
        print(f"wrote {EXPECTED.relative_to(REPO)} ({len(result['expected'])} questions)")
        return 0
    if EXPECTED.read_text() != text:
        print("qa_eval_expected.json is out of date; run scripts/qa_oracle.py --write")
        return 1
    print("qa_eval_expected.json matches the oracle")
    return 0


if __name__ == "__main__":
    sys.exit(main())
