"""Shared read access to a workspace for long-running servers (the API and MCP server).

Loading the snapshot and categorizing every transaction takes a moment, so the loaded
data is kept and reloaded only when a file it was built from changes on disk: the
workspace config (timezone, snapshot path), the settings, the category rules, the
snapshot or the latest report.
Nothing here writes to the workspace.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from tally.ai.categorize import Categorizer, CategoryCache, CategoryRules, default_rules
from tally.ai.provider import LLMProvider
from tally.ai.tools import QAData
from tally.audit import sha256_file
from tally.reconcile.model import ReconReport
from tally.settings import (
    RULES_FILE,
    SETTINGS_FILE,
    Settings,
    apply_nicknames,
    load_own_rules,
    load_settings,
)
from tally.workspace import Workspace, WorkspaceError


def workspace_data(ws: Workspace, report: ReconReport | None, *,
                   provider: LLMProvider | None = None) -> QAData:  # fmt: skip
    """The workspace's data as every reader sees it: settings, nicknames and own rules applied."""
    settings = load_settings(ws)
    own = load_own_rules(ws, settings)
    rules = CategoryRules.model_construct(
        rules=[*own.rules, *default_rules(settings.profile).rules]
    )
    categorizer = Categorizer(
        rules=rules,
        provider=provider,
        cache=CategoryCache(ws.cache_dir / "categories.json") if provider is not None else None,
        categories=settings.spend_categories,
    )
    config = ws.config()
    raw = ws.snapshot()
    shown = apply_nicknames(raw, settings)
    return QAData(shown, ZoneInfo(config.timezone), report=report, categorizer=categorizer,
                  spend_categories=settings.spend_categories,
                  categorize_from=raw if shown is not raw else None)  # fmt: skip


@dataclass
class _Loaded:
    key: tuple[tuple[int, int], ...]
    data: QAData
    snapshot_sha256: str


def _stamp(path: Path) -> tuple[int, int]:
    """Modification time and size; (0, 0) for a missing file."""
    if not path.exists():
        return (0, 0)
    stat = path.stat()
    return (stat.st_mtime_ns, stat.st_size)


class WorkspaceReader:
    def __init__(self, root: Path) -> None:
        self.ws = Workspace(root)
        self._loaded: _Loaded | None = None

    def report(self) -> ReconReport | None:
        """The latest report, or None if no reconciliation has run. No workspace: error."""
        try:
            return self.ws.latest_report()
        except WorkspaceError:
            if not self.ws.exists():
                raise
            return None

    def _key(self) -> tuple[tuple[int, int], ...]:
        files = (
            self.ws.config_path,
            self.ws.dir / RULES_FILE,
            self.ws.dir / SETTINGS_FILE,
            self.ws.resolve(self.ws.config().snapshot),
            self.ws.reports_dir / "latest.json",
        )
        return tuple(_stamp(f) for f in files)

    def _load(self) -> _Loaded:
        key = self._key()
        if self._loaded is None or self._loaded.key != key:
            config = self.ws.config()
            data = workspace_data(self.ws, self.report())
            self._loaded = _Loaded(key, data, sha256_file(self.ws.resolve(config.snapshot)))
        return self._loaded

    def data(self) -> QAData:
        return self._load().data

    def settings(self) -> Settings:
        return load_settings(self.ws)

    def snapshot_sha256(self) -> str:
        return self._load().snapshot_sha256
