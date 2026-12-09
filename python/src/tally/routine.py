"""The daily routine: a morning summary as a desktop notification, and on macOS two
launchd agents, one that keeps the API and dashboard running and one that sends the
summary at a set time.

The summary is computed in code from the same facts as the Today page (cash, what is
new, alerts, budgets) plus the answers to the pinned questions; no model is involved.
"What is new" uses the same watermark as Today, kept per workspace in
``.tally/cache/notify.json``, so each notification covers what arrived since the last
one.

The agents run ``python -m tally`` with the interpreter Tally is installed in. They are
given no environment variables, so no token or key ever lands in a plist; without an
Anthropic key the API answers offline. Nothing here talks to a bank.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from tally.ai.tools import QAData
from tally.insights.budgets import BUDGETS_FILE, BudgetError, compute_budgets, load_budgets
from tally.insights.pinned import answer_pinned
from tally.insights.subscriptions import main_currency
from tally.insights.today import compute_today
from tally.models.money import format_minor_units
from tally.settings import Settings
from tally.workspace import Workspace

STATE_FILE = "notify.json"
SERVE_LABEL = "local.tally.serve"
MORNING_LABEL = "local.tally.morning"
_CITATIONS = re.compile(r"\s*\[[^\]]*\]\s*$")


class RoutineError(ValueError):
    """The routine cannot be set up as asked."""


@dataclass(frozen=True)
class Morning:
    title: str
    subtitle: str
    lines: list[str] = field(default_factory=list)
    pinned: list[tuple[str, str]] = field(default_factory=list)
    watermark: dt.datetime | None = None

    @property
    def body(self) -> str:
        """What the notification shows: the headline lines only."""
        return "\n".join(self.lines)

    def text(self) -> str:
        out = [f"{self.title}: {self.subtitle}", *self.lines]
        if self.pinned:
            out += ["", "Pinned questions:"]
            out += [f"- {q}\n  {a}" for q, a in self.pinned]
        return "\n".join(out)


def _money(cents: int, currency: str) -> str:
    return format_minor_units(abs(cents), currency)


def _names(items: Sequence[str]) -> str:
    return ", ".join(items[:3]) + (f" and {len(items) - 3} more" if len(items) > 3 else "")


def morning_summary(ws: Workspace, data: QAData, settings: Settings,
                    since: dt.datetime | None) -> Morning:  # fmt: skip
    today = compute_today(data, since)
    currency = today.currency
    accounts = len(today.accounts)
    lines = [f"Cash {_money(today.cash_total_cents, currency)} across {accounts} "
             f"account{'' if accounts == 1 else 's'}"]  # fmt: skip
    new = today.since
    if new.count:
        lines.append(f"{new.count} new: {_money(new.outflow_cents, currency)} out, "
                     f"{_money(new.inflow_cents, currency)} in")  # fmt: skip
    else:
        lines.append("Nothing new since the last summary")
    if new.alert_count:
        first = new.alerts[0].title if new.alerts else ""
        lines.append(f"{new.alert_count} new alert{'' if new.alert_count == 1 else 's'}: {first}")
    try:
        currency_b = main_currency(data)
        limits = load_budgets(ws.dir / BUDGETS_FILE, currency_b, data.spend_categories)
        budgets = compute_budgets(data, limits, currency_b).budgets if limits else []
    except BudgetError:
        budgets = []
    over = [b.category for b in budgets if b.status == "over"]
    at_risk = [b.category for b in budgets if b.status == "at_risk"]
    if over or at_risk:
        parts = ([f"over: {_names(over)}"] if over else []) + (
            [f"at risk: {_names(at_risk)}"] if at_risk else []
        )
        lines.append("Budgets " + "; ".join(parts))
    pinned = [
        (p.question, _CITATIONS.sub("", p.answer))
        for p in answer_pinned(data, settings.pinned).questions
    ]
    return Morning(title="Tally", subtitle=f"Data through {today.as_of.isoformat()}",
                   lines=lines, pinned=pinned, watermark=today.watermark)  # fmt: skip


# -- the watermark ---------------------------------------------------------------------


def last_watermark(ws: Workspace) -> dt.datetime | None:
    path = ws.cache_dir / STATE_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return dt.datetime.fromisoformat(raw["watermark"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_watermark(ws: Workspace, watermark: dt.datetime) -> None:
    path = ws.cache_dir / STATE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"watermark": watermark.isoformat()}) + "\n", encoding="utf-8")


# -- showing it ------------------------------------------------------------------------

Runner = Callable[[list[str]], subprocess.CompletedProcess[str]]


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, check=False)  # noqa: S603


# The text is passed as arguments, never spliced into the script, so nothing in a vendor
# name can change what osascript runs.
_OSASCRIPT = (
    "on run argv",
    "display notification (item 1 of argv) with title (item 2 of argv) subtitle (item 3 of argv)",
    "end run",
)


def notification_command(morning: Morning, platform: str = sys.platform) -> list[str] | None:
    """The command that shows ``morning`` as a desktop notification, or None if none can."""
    if platform == "darwin":
        script = [part for line in _OSASCRIPT for part in ("-e", line)]
        return ["osascript", *script, morning.body, morning.title, morning.subtitle]
    if platform.startswith("linux") and shutil.which("notify-send"):
        return ["notify-send", f"{morning.title}: {morning.subtitle}", morning.body]
    return None


def show(morning: Morning, *, platform: str = sys.platform, run: Runner = _run) -> bool:
    command = notification_command(morning, platform)
    if command is None:
        return False
    return run(command).returncode == 0


# -- launchd agents (macOS) ------------------------------------------------------------


def parse_time(text: str) -> dt.time:
    match = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", text.strip())
    if match is None:
        raise RoutineError(f"--at must be HH:MM on a 24-hour clock, got {text!r}")
    return dt.time(int(match.group(1)), int(match.group(2)))


def _tally(root: Path, python: str) -> list[str]:
    return [python, "-m", "tally", "--dir", str(root)]


def agents(root: Path, *, at: dt.time, port: int = 8000, dashboard: Path | None = None,
           serve: bool = True, python: str = sys.executable) -> dict[str, bytes]:  # fmt: skip
    """The launchd agent plists, by file name."""
    root = root.resolve()
    logs = root / ".tally" / "logs"
    out: dict[str, bytes] = {}
    if serve:
        args = [*_tally(root, python), "serve", "--port", str(port)]
        if dashboard is not None:
            args += ["--dashboard", str(dashboard.resolve())]
        out[f"{SERVE_LABEL}.plist"] = plistlib.dumps({
            "Label": SERVE_LABEL,
            "ProgramArguments": args,
            "RunAtLoad": True,
            "KeepAlive": True,
            "StandardOutPath": str(logs / "serve.log"),
            "StandardErrorPath": str(logs / "serve.log"),
        })  # fmt: skip
    out[f"{MORNING_LABEL}.plist"] = plistlib.dumps({
        "Label": MORNING_LABEL,
        "ProgramArguments": [*_tally(root, python), "notify"],
        "StartCalendarInterval": {"Hour": at.hour, "Minute": at.minute},
        "StandardOutPath": str(logs / "morning.log"),
        "StandardErrorPath": str(logs / "morning.log"),
    })  # fmt: skip
    return out


def default_agents_dir() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def _domain() -> str:
    return f"gui/{os.getuid()}"


def install(plists: dict[str, bytes], agents_dir: Path, root: Path, *,
            run: Runner = _run) -> list[Path]:  # fmt: skip
    """Write the agents and (re)load them. Returns the files written."""
    (root.resolve() / ".tally" / "logs").mkdir(parents=True, exist_ok=True)
    agents_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, body in plists.items():
        path = agents_dir / name
        run(["launchctl", "bootout", _domain(), str(path)])  # not loaded yet is fine
        path.write_bytes(body)
        result = run(["launchctl", "bootstrap", _domain(), str(path)])
        if result.returncode != 0:
            raise RoutineError(f"launchctl could not load {path}: {result.stderr.strip()}")
        written.append(path)
    return written


def remove(agents_dir: Path, *, run: Runner = _run) -> list[Path]:
    """Unload and delete Tally's agents. Returns the files removed."""
    removed = []
    for label in (SERVE_LABEL, MORNING_LABEL):
        path = agents_dir / f"{label}.plist"
        if path.exists():
            run(["launchctl", "bootout", _domain(), str(path)])
            path.unlink()
            removed.append(path)
    return removed


def status(agents_dir: Path, *, run: Runner = _run) -> dict[str, str]:
    """For each agent: not installed, installed (not loaded) or loaded."""
    out = {}
    for label in (SERVE_LABEL, MORNING_LABEL):
        if not (agents_dir / f"{label}.plist").exists():
            out[label] = "not installed"
            continue
        loaded = run(["launchctl", "print", f"{_domain()}/{label}"]).returncode == 0
        out[label] = "loaded" if loaded else "installed, not loaded"
    return out
