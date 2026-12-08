"""Vendor-name normalization and similarity.

Bank descriptors and accounting entries spell the same vendor differently: case, legal
suffixes ("Inc", "LLC"), payment-processor prefixes ("SQ *", "PAYPAL *"), store numbers,
locations and phone numbers on card descriptors, punctuation and truncation. The rules
here are generic patterns of card and ACH descriptors, not a list of known vendors.

Similarity is an integer from 0 to 100 so it can be compared, sorted and serialized
exactly.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

from rapidfuzz import fuzz

LEGAL_SUFFIX_WORDS = frozenset(
    {"inc", "incorporated", "llc", "llp", "ltd", "limited", "corp", "corporation", "co",
     "company", "plc", "gmbh", "sa", "bv", "pty", "lp"}
)  # fmt: skip
US_STATES = frozenset(
    {"al", "ak", "az", "ar", "ca", "co", "ct", "de", "dc", "fl", "ga", "hi", "id", "il", "in",
     "ia", "ks", "ky", "la", "me", "md", "ma", "mi", "mn", "ms", "mo", "mt", "ne", "nv", "nh",
     "nj", "nm", "ny", "nc", "nd", "oh", "ok", "or", "pa", "ri", "sc", "sd", "tn", "tx", "ut",
     "vt", "va", "wa", "wv", "wi", "wy"}
)  # fmt: skip
# A leading token followed by "*" is how card networks mark the processor or platform:
# "SQ *BLUE BOTTLE", "PAYPAL *NOTION", "TST* JOES". Up to 12 characters before the "*".
_PROCESSOR_PREFIX = re.compile(r"^[a-z0-9][a-z0-9 .]{0,11}\s?\*\s*")
_PHONE = re.compile(r"\b\d{3}[-. ]\d{3}[-. ]\d{4}\b")
_STORE_NUMBER = re.compile(r"#\s*\d+|\b\d{3,}\b")
_NON_WORD = re.compile(r"[^a-z0-9]+")
MIN_TRUNCATION_PREFIX = 8
MIN_WORDS_WITH_STATE = 3  # name, city, state


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


@lru_cache(maxsize=65536)
def normalize_vendor(name: str) -> str:
    """Lowercase words with processor prefixes, numbers, locations and suffixes removed.

    >>> normalize_vendor("SQ *Blue Bottle Coffee #1234 SAN FRANCISCO CA")
    'blue bottle coffee san francisco'
    >>> normalize_vendor("Figma, Inc.")
    'figma'
    """
    text = _strip_accents(name).lower().strip()
    text = _PROCESSOR_PREFIX.sub("", text)
    text = _PHONE.sub(" ", text)
    text = _STORE_NUMBER.sub(" ", text)
    words = _NON_WORD.sub(" ", text).split()
    # Drop a trailing US state code after a city ("... austin tx"), then legal suffixes.
    if len(words) >= MIN_WORDS_WITH_STATE and words[-1] in US_STATES:
        words = words[:-1]
    while len(words) > 1 and words[-1] in LEGAL_SUFFIX_WORDS:
        words = words[:-1]
    return " ".join(words)


@lru_cache(maxsize=262144)
def vendor_similarity(a: str, b: str) -> int:
    """Similarity of two vendor strings, 0-100, symmetric.

    The maximum of three views of the normalized names:
    - weighted ratio (handles reordered words and one name containing the other);
    - character ratio with spaces removed ("Cash(Checking)" vs "Cash (Checking)");
    - truncation: one compact name is a prefix of the other and at least 8 characters.
    """
    na, nb = normalize_vendor(a), normalize_vendor(b)
    if not na or not nb:
        return 0
    if na == nb:
        return 100
    ca, cb = na.replace(" ", ""), nb.replace(" ", "")
    scores = [fuzz.WRatio(na, nb), fuzz.ratio(ca, cb)]
    short, long_ = sorted((ca, cb), key=len)
    if len(short) >= MIN_TRUNCATION_PREFIX and long_.startswith(short):
        scores.append(95)
    return min(100, round(max(scores)))


def best_similarity(name: str, candidates: tuple[str | None, ...]) -> int:
    """Highest similarity of ``name`` against any non-empty candidate."""
    return max((vendor_similarity(name, c) for c in candidates if c), default=0)


_REF_CHARS = re.compile(r"[^a-z0-9]")
MIN_REFERENCE_LENGTH = 4


def normalize_reference(ref: str | None) -> str:
    return _REF_CHARS.sub("", (ref or "").lower())


def reference_matches(ref: str | None, haystacks: tuple[str | None, ...]) -> bool:
    """True if the normalized reference (4+ characters) appears in any bank text field."""
    needle = normalize_reference(ref)
    if len(needle) < MIN_REFERENCE_LENGTH:
        return False
    return any(needle in normalize_reference(h) for h in haystacks if h)
