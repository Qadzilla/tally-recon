"""The dashboard formats money with its own copy of the currency tables; they must agree.

web/src/lib/format.ts cannot import Python, so it lists the currencies whose minor units
are not 2, and the symbols. A currency added on one side only would show amounts off by
a factor of 10 or 100 in the dashboard.
"""

from __future__ import annotations

import re

from tally.models.money import CURRENCY_SYMBOLS, MINOR_UNITS
from tests.conftest import REPO_ROOT

FORMAT_TS = REPO_ROOT / "web" / "src" / "lib" / "format.ts"


def _object(name: str) -> dict[str, str]:
    text = FORMAT_TS.read_text(encoding="utf-8")
    body = re.search(rf"export const {name}: Record<string, \w+> = \{{(.*?)\}};", text, re.S)
    assert body is not None, f"{name} not found in {FORMAT_TS}"
    pairs = re.findall(r'(\w+): ("?)([^",\s]+)\2', body.group(1))
    return {key: value for key, _quote, value in pairs}


def test_minor_units_agree() -> None:
    web = {code: int(places) for code, places in _object("MINOR_UNITS").items()}
    python = {code: places for code, places in MINOR_UNITS.items() if places != 2}
    assert web == python


def test_symbols_agree() -> None:
    assert _object("SYMBOLS") == CURRENCY_SYMBOLS
