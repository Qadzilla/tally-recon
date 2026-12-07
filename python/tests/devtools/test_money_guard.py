from __future__ import annotations

from pathlib import Path

import pytest

from tally.devtools.money_guard import check_paths, check_source, main

SRC = Path(__file__).resolve().parents[2] / "src" / "tally"


def test_package_source_is_clean() -> None:
    findings = check_paths([SRC])
    assert findings == [], "\n".join(str(f) for f in findings)


@pytest.mark.parametrize(
    "snippet",
    [
        "x = float(cents)",
        "amount = 12.5",
        "total_cents: float = 0",
        "def f(balance: float) -> None: ...",
        "def f(amount: int | float) -> None: ...",
        "per_month = burn / 3",
        "ratio = cash_balance / months",
        "make(amount=1.5)",
        "ok = amount > 0.5",
        "row['amount'] = -3.0",
        "self.fee = 0.25",
    ],
)
def test_guard_flags_float_money(snippet: str) -> None:
    assert check_source(snippet), snippet


@pytest.mark.parametrize(
    "snippet",
    [
        "amount = 12",
        "per_month = burn // 3",
        "confidence = 0.95",
        "score = matched / total_items  # money-guard: ok - count ratio, not money",
        "q, r = divmod(amount, 100)",
        "threshold: float = 0.8",
    ],
)
def test_guard_allows_integer_money_and_non_money_floats(snippet: str) -> None:
    assert check_source(snippet) == [], snippet


def test_opt_out_requires_reason() -> None:
    assert check_source("amount = 1.5  # money-guard: ok")
    assert not check_source("amount = 1.5  # money-guard: ok - test fixture")


def test_main_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text("amount = 1.5\n")
    assert main([str(bad)]) == 1
    good = tmp_path / "good.py"
    good.write_text("amount = 1\n")
    assert main([str(good)]) == 0
    assert "no floats" in capsys.readouterr().out
