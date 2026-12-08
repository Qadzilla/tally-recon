"""Vendor-name variants for synthetic books.

These transformations imitate how the same vendor gets written differently across
systems. They are generic string operations and deliberately do not use the matcher's
alias dictionary, so the benchmark measures whether matching generalizes rather than
whether it memorized the generator.
"""

from __future__ import annotations

import random
import re
from collections.abc import Callable

Transform = Callable[[str, random.Random], str]

LEGAL_SUFFIXES = (", Inc.", " Inc", " LLC", ", LLC", " Ltd", " Corp.", " Co.")
PROCESSOR_PREFIXES = ("SQ *", "TST* ", "PAYPAL *", "SP * ", "PY *", "STRIPE* ")
CITY_SUFFIXES = (" NEW YORK NY", " SAN FRANCISCO CA", " AUSTIN TX", " 855-555-0142")


def _upper(name: str, _rng: random.Random) -> str:
    return name.upper()


def _lower(name: str, _rng: random.Random) -> str:
    return name.lower()


def _legal_suffix(name: str, rng: random.Random) -> str:
    if re.search(r"\b(inc|llc|ltd|corp|co)\.?$", name, re.IGNORECASE):
        return re.sub(r",?\s*\b(inc|llc|ltd|corp|co)\.?$", "", name, flags=re.IGNORECASE)
    return name + rng.choice(LEGAL_SUFFIXES)


def _punctuation(name: str, _rng: random.Random) -> str:
    out = re.sub(r"[.\-&']", " ", name)
    return re.sub(r"\s+", " ", out).strip() if out != name else name.replace(" ", "")


def _processor_prefix(name: str, rng: random.Random) -> str:
    return rng.choice(PROCESSOR_PREFIXES) + name.upper()


def _store_number(name: str, rng: random.Random) -> str:
    return f"{name} #{rng.randint(100, 9999)}"


def _city_suffix(name: str, rng: random.Random) -> str:
    return name.upper() + rng.choice(CITY_SUFFIXES)


def _truncate(name: str, rng: random.Random) -> str:
    limit = rng.randint(12, 16)
    return name[:limit].rstrip() if len(name) > limit else name


def _typo(name: str, rng: random.Random) -> str:
    letters = [i for i, c in enumerate(name) if c.isalpha()]
    if len(letters) < 5:
        return name
    i = rng.choice(letters[1:-1])
    if rng.random() < 0.5:
        return name[:i] + name[i + 1 :]  # drop a letter
    return name[:i] + name[i + 1] + name[i] + name[i + 2 :]  # swap with the next


def _drop_word(name: str, rng: random.Random) -> str:
    words = name.split()
    if len(words) < 3:
        return name
    del words[rng.randrange(1, len(words))]
    return " ".join(words)


LEVELS: dict[int, tuple[Transform, ...]] = {
    1: (_upper, _lower, _legal_suffix, _punctuation),
    2: (_upper, _legal_suffix, _punctuation, _processor_prefix, _store_number, _city_suffix),
    3: (
        _legal_suffix,
        _processor_prefix,
        _store_number,
        _city_suffix,
        _truncate,
        _typo,
        _drop_word,
    ),
}


def make_variant(name: str, level: int, rng: random.Random) -> str:
    """Apply one or two transformations from ``level`` (1 easy to 3 hard).

    Always returns a string different from ``name`` when a change is possible.
    """
    pool = LEVELS[level]
    count = 1 if level == 1 else rng.choice((1, 2))
    out = name
    for fn in rng.sample(pool, k=min(count, len(pool))):
        out = fn(out, rng)
    if out == name:
        out = _legal_suffix(name, rng)
    return out
