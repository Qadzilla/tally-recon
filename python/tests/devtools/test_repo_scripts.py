"""The coverage gate and the coverage badge read coverage.xml the way CI relies on."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

from tests.conftest import REPO_ROOT


def _script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _class(filename: str, hits: list[int]) -> str:
    lines = "".join(f'<line number="{i}" hits="{h}"/>' for i, h in enumerate(hits, 1))
    return f'<class filename="{filename}"><lines>{lines}</lines></class>'


def _coverage_xml(path: Path, classes: dict[str, list[int]]) -> Path:
    covered = sum(1 for hits in classes.values() for h in hits if h)
    valid = sum(len(hits) for hits in classes.values())
    body = "".join(_class(f, h) for f, h in classes.items())
    path.write_text(
        f'<coverage lines-covered="{covered}" lines-valid="{valid}">'
        f"<packages><package><classes>{body}</classes></package></packages></coverage>",
        encoding="utf-8",
    )
    return path


def _all_floors(module: ModuleType, hits: list[int]) -> dict[str, list[int]]:
    # One file per floor key, so every floor has data.
    files: dict[str, list[int]] = {}
    for key in module.FLOORS:
        files[f"src/{key}" if key.endswith(".py") else f"src/{key}/x.py"] = hits
    return files


def test_check_coverage_passes_when_every_floor_is_met(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gate = _script("check_coverage")
    xml = _coverage_xml(tmp_path / "c.xml", _all_floors(gate, [1] * 10))
    assert gate.main(str(xml)) == 0
    assert "FAIL" not in capsys.readouterr().out


def test_a_single_file_floor_is_not_hidden_by_its_package(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gate = _script("check_coverage")
    files = _all_floors(gate, [1] * 10)
    files["src/tally/ai/validators.py"] = [1] * 5 + [0] * 5  # 50% in a well-covered package
    files["src/tally/ai/other.py"] = [1] * 1000
    xml = _coverage_xml(tmp_path / "c.xml", files)
    assert gate.main(str(xml)) == 1
    out = capsys.readouterr().out
    assert "tally/ai/validators.py    50% (floor 90%) FAIL" in out
    assert "tally/ai                  " in out


def test_a_floor_with_no_files_fails(tmp_path: Path) -> None:
    gate = _script("check_coverage")
    files = _all_floors(gate, [1] * 10)
    del files["src/tally/rho/x.py"]  # a renamed package must not pass silently
    assert gate.main(str(_coverage_xml(tmp_path / "c.xml", files))) == 1


def test_badge_rounds_down_and_picks_a_color(tmp_path: Path) -> None:
    badge = _script("coverage_badge")
    xml = _coverage_xml(tmp_path / "c.xml", {"src/tally/a.py": [1] * 899 + [0] * 101})
    out = tmp_path / "coverage.svg"
    assert badge.main([str(xml), str(out)]) == 0
    svg = out.read_text(encoding="utf-8")
    assert "coverage: 89%" in svg  # 89.9% is shown as 89%, never rounded up
    assert badge.color(89) == "#9e9d24"
    assert badge.color(90) == "#2e7d32"
    assert badge.color(79) == "#c62828"


def test_badge_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert _script("coverage_badge").main([]) == 2
    assert "Usage" in capsys.readouterr().err
