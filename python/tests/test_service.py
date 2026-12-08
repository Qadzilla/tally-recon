"""The shared reader used by the API and MCP server reloads when its inputs change."""

from __future__ import annotations

from pathlib import Path

from tally.demo import create_demo
from tally.service import WorkspaceReader


def test_reader_keeps_data_until_an_input_file_changes(tmp_path: Path) -> None:
    ws = create_demo(tmp_path)
    reader = WorkspaceReader(ws.root)
    first = reader.data()
    assert reader.data() is first

    rules = ws.dir / "category_rules.yaml"
    text = "version: 1\nrules:\n  - category: Rent and office\n    keywords: [notion]\n"
    rules.write_text(text, encoding="utf-8")
    after_rules = reader.data()
    assert after_rules is not first

    config = ws.config_path
    config.write_text(config.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    after_config = reader.data()
    assert after_config is not after_rules

    ws.run()
    assert reader.data() is not after_config
