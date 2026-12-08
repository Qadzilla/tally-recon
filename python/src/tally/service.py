"""Shared read access to a workspace for long-running servers (the API and MCP server).

Loading the snapshot and categorizing every transaction takes a moment, so the loaded
data is kept and reloaded only when a file it was built from changes on disk: the
workspace config (timezone, snapshot path), the category rules, the snapshot or the
latest report.
Nothing here writes to the workspace.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from tally.ai.categorize import Categorizer, load_rules
from tally.ai.tools import QAData
from tally.audit import sha256_file
from tally.reconcile.model import ReconReport
from tally.workspace import Workspace, WorkspaceError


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
            self.ws.dir / "category_rules.yaml",
            self.ws.resolve(self.ws.config().snapshot),
            self.ws.reports_dir / "latest.json",
        )
        return tuple(_stamp(f) for f in files)

    def _load(self) -> _Loaded:
        key = self._key()
        if self._loaded is None or self._loaded.key != key:
            config = self.ws.config()
            categorizer = Categorizer(rules=load_rules(self.ws.dir / "category_rules.yaml"))
            data = QAData(self.ws.snapshot(), ZoneInfo(config.timezone), report=self.report(),
                          categorizer=categorizer)  # fmt: skip
            self._loaded = _Loaded(key, data, sha256_file(self.ws.resolve(config.snapshot)))
        return self._loaded

    def data(self) -> QAData:
        return self._load().data

    def snapshot_sha256(self) -> str:
        return self._load().snapshot_sha256
