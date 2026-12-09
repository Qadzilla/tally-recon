"""The daily routine: the morning summary, the notification command and launchd agents."""

from __future__ import annotations

import datetime as dt
import plistlib
import subprocess
from pathlib import Path

import pytest

from tally import routine
from tally.demo import create_demo
from tally.insights.today import compute_today
from tally.models.money import format_minor_units
from tally.service import workspace_data
from tally.settings import load_settings
from tally.workspace import Workspace


@pytest.fixture(scope="module")
def demo(tmp_path_factory: pytest.TempPathFactory) -> Workspace:
    root = tmp_path_factory.mktemp("routine")
    create_demo(root).run()
    return Workspace(root)


class Recorder:
    def __init__(self, codes: dict[str, int] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.codes = codes or {}

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        code = next((c for word, c in self.codes.items() if word in args), 0)
        return subprocess.CompletedProcess(args, code, "", "boom" if code else "")


def test_morning_summary_matches_today(demo: Workspace) -> None:
    data = workspace_data(demo, demo.latest_report())
    morning = routine.morning_summary(demo, data, load_settings(demo), None)
    today = compute_today(data, None)
    cash = format_minor_units(today.cash_total_cents, today.currency)
    assert morning.subtitle == f"Data through {today.as_of.isoformat()}"
    assert morning.lines[0].startswith(f"Cash {cash} across {len(today.accounts)} accounts")
    assert morning.lines[1].startswith(f"{today.since.count} new: ")
    assert any(line.startswith("Budgets over: ") for line in morning.lines)
    assert [q for q, _ in morning.pinned] == load_settings(demo).pinned
    assert all("[" not in a for _, a in morning.pinned)  # cited IDs are left out
    assert morning.watermark == today.watermark
    assert morning.body == "\n".join(morning.lines)
    assert "Pinned questions:" in morning.text()

    later = routine.morning_summary(demo, data, load_settings(demo), morning.watermark)
    assert later.lines[1] == "Nothing new since the last summary"


def test_the_watermark_is_kept_per_workspace(tmp_path: Path) -> None:
    ws = Workspace(tmp_path)
    assert routine.last_watermark(ws) is None
    mark = dt.datetime(2026, 11, 30, 21, 51, tzinfo=dt.UTC)
    routine.save_watermark(ws, mark)
    assert routine.last_watermark(ws) == mark
    (ws.cache_dir / routine.STATE_FILE).write_text("not json")
    assert routine.last_watermark(ws) is None


def test_notification_text_is_passed_as_arguments_never_as_script() -> None:
    morning = routine.Morning("Tally", "Data through 2026-11-30", ['Paid "Joe\'s" \\ done'])
    command = routine.notification_command(morning, "darwin")
    assert command is not None
    assert command[0] == "osascript"
    assert command[-3:] == [morning.body, "Tally", "Data through 2026-11-30"]
    assert all(morning.body not in part for part in command[1:-3])
    run = Recorder()
    assert routine.show(morning, platform="darwin", run=run)
    assert run.calls == [command]
    assert not routine.show(morning, platform="darwin", run=Recorder({"osascript": 1}))


def test_notifiers_on_other_platforms(monkeypatch: pytest.MonkeyPatch) -> None:
    morning = routine.Morning("Tally", "today", ["a"])
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    assert routine.notification_command(morning, "linux") == ["notify-send", "Tally: today", "a"]
    monkeypatch.setattr("shutil.which", lambda _name: None)
    assert routine.notification_command(morning, "linux") is None
    assert not routine.show(morning, platform="win32", run=Recorder())


def test_parse_time() -> None:
    assert routine.parse_time("7:05") == dt.time(7, 5)
    assert routine.parse_time(" 23:59 ") == dt.time(23, 59)
    for bad in ("24:00", "7", "7:5", "noon"):
        with pytest.raises(routine.RoutineError):
            routine.parse_time(bad)


def test_agents(tmp_path: Path) -> None:
    out = tmp_path / "web-out"
    plists = routine.agents(tmp_path, at=dt.time(7, 30), port=8123, dashboard=out,
                            python="/opt/py")  # fmt: skip
    serve = plistlib.loads(plists[f"{routine.SERVE_LABEL}.plist"])
    morning = plistlib.loads(plists[f"{routine.MORNING_LABEL}.plist"])
    base = ["/opt/py", "-m", "tally", "--dir", str(tmp_path.resolve())]
    assert serve["ProgramArguments"] == [*base, "serve", "--port", "8123", "--dashboard",
                                         str(out.resolve())]  # fmt: skip
    assert (serve["KeepAlive"], serve["RunAtLoad"]) == (True, True)
    assert morning["ProgramArguments"] == [*base, "notify"]
    assert morning["StartCalendarInterval"] == {"Hour": 7, "Minute": 30}
    for agent in (serve, morning):
        assert "EnvironmentVariables" not in agent  # no token or key is ever written
        assert agent["StandardErrorPath"].startswith(str(tmp_path.resolve() / ".tally" / "logs"))
    only = routine.agents(tmp_path, at=dt.time(8, 0), serve=False)
    assert list(only) == [f"{routine.MORNING_LABEL}.plist"]


def test_install_status_and_remove(tmp_path: Path) -> None:
    agents_dir = tmp_path / "LaunchAgents"
    plists = routine.agents(tmp_path, at=dt.time(8, 0))
    assert set(routine.status(agents_dir, run=Recorder()).values()) == {"not installed"}

    run = Recorder()
    written = routine.install(plists, agents_dir, tmp_path, run=run)
    assert sorted(p.name for p in written) == sorted(plists)
    assert (tmp_path / ".tally" / "logs").is_dir()
    verbs = [c[1] for c in run.calls]
    assert verbs == ["bootout", "bootstrap"] * 2
    assert set(routine.status(agents_dir, run=Recorder()).values()) == {"loaded"}
    states = routine.status(agents_dir, run=Recorder({"print": 1}))
    assert set(states.values()) == {"installed, not loaded"}

    with pytest.raises(routine.RoutineError, match="could not load"):
        routine.install(plists, agents_dir, tmp_path, run=Recorder({"bootstrap": 1}))

    removed = routine.remove(agents_dir, run=Recorder())
    assert sorted(p.name for p in removed) == sorted(plists)
    assert list(agents_dir.iterdir()) == []
    assert routine.remove(agents_dir, run=Recorder()) == []
