"""What the Settings page shows: data source, accounts, categories, rules and vendors."""

from __future__ import annotations

from collections import defaultdict
from typing import Literal

from tally.ai.categorize import PROFILE_CATEGORIES, UNCATEGORIZED
from tally.ai.tools import QAData
from tally.api.schemas import AccountOut, DataSourceOut, RuleOut, SettingsOut, VendorOut
from tally.ingest.statement import SOURCE as BANK_EXPORT
from tally.insights.subscriptions import main_currency
from tally.rho.models import Transaction
from tally.settings import Settings, load_own_rules
from tally.snapshot import Snapshot
from tally.workspace import Workspace

VENDORS_SHOWN = 300

Kind = Literal["sample", "bank_export", "rho"]


def data_kind(snapshot: Snapshot) -> Kind:
    if snapshot.source.startswith(BANK_EXPORT):
        return "bank_export"
    if snapshot.source.startswith("rho-production"):
        return "rho"
    return "sample"


LABELS: dict[Kind, str] = {
    "sample": "Sample data (Rho sandbox and synthetic books)",
    "bank_export": "Your bank statement exports",
    "rho": "Your Rho account",
}


def _accounts(raw: Snapshot) -> list[AccountOut]:
    by_account: dict[str, list[Transaction]] = defaultdict(list)
    for t in raw.transactions:
        by_account[t.account_id].append(t)
    out = []
    for a in raw.accounts:
        txns = by_account.get(a.id, [])
        dates = sorted(t.initiated_at.date().isoformat() for t in txns)
        extra = a.model_extra or {}
        out.append(AccountOut(
            id=a.id, name=a.account_name or a.account_type, type=a.account_type,
            balance_cents=a.balance.amount, balance_known=bool(extra.get("balance_known", True)),
            balance_as_of=extra.get("balance_as_of"), transactions=len(txns),
            first_date=dates[0] if dates else None, last_date=dates[-1] if dates else None,
        ))  # fmt: skip
    return out


def _vendors(raw: Snapshot, data: QAData, settings: Settings) -> list[VendorOut]:
    groups: dict[str, list[Transaction]] = defaultdict(list)
    for t in raw.transactions:
        groups[" ".join(t.counterparty_name.split())].append(t)
    rows = []
    for name, txns in groups.items():
        latest = max(txns, key=lambda t: (t.initiated_at, t.id))
        cat = data.categories.get(latest.id)
        nickname = settings.nickname(name)
        rows.append(VendorOut(
            bank_name=name, nickname=nickname if nickname != name else None,
            category=cat.category if cat else UNCATEGORIZED,
            category_source=cat.source if cat else "none",
            rule=cat.detail if cat and cat.source == "rule" else None,
            count=len(txns),
            spent_cents=-sum(t.amount.amount for t in txns if t.amount.amount < 0),
            received_cents=sum(t.amount.amount for t in txns if t.amount.amount > 0),
            last_date=latest.initiated_at.date().isoformat(),
        ))  # fmt: skip
    rows.sort(key=lambda v: (-v.spent_cents, -v.received_cents, v.bank_name))
    return rows


def settings_view(ws: Workspace, data: QAData, settings: Settings, *,
                  read_only: bool) -> SettingsOut:  # fmt: skip
    raw = ws.snapshot()
    kind = data_kind(raw)
    vendors = _vendors(raw, data, settings)
    own = load_own_rules(ws, settings)
    rules = [RuleOut(keyword=k, category=r.category) for r in own.rules for k in r.keywords]
    return SettingsOut(
        profile=settings.profile,
        currency=main_currency(data),
        categories=list(settings.categories),
        spend_categories=list(settings.spend_categories),
        built_in=list(PROFILE_CATEGORIES[settings.profile]),
        rules=rules,
        vendors=vendors[:VENDORS_SHOWN],
        uncategorized=sum(1 for v in vendors if v.category == UNCATEGORIZED),
        nicknames=len(settings.nicknames),
        pinned=list(settings.pinned),
        data=DataSourceOut(
            kind=kind,
            label=LABELS[kind],
            workspace=None if read_only else str(ws.root),
            updated_at=raw.fetched_at,
            accounts=_accounts(raw),
        ),
        read_only=read_only,
    )
