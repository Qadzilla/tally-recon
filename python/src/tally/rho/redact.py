"""Secret handling: a token wrapper that never prints itself, and text redaction.

Redaction is applied to exception messages, log records and recorded fixtures. It works
in two layers: exact replacement of every secret value Tally knows about, and pattern
replacement for token-shaped strings it does not know about (bearer headers, Rho and
Anthropic key prefixes, signed URL query parameters).

Log records: :func:`redacting_logger` returns one of Tally's loggers (``tally.rho``,
``tally.ai``) with a :class:`RedactingFilter` installed, and :func:`register_secret`
adds a value (the Rho token, the Anthropic key) that every such filter replaces from
then on. Registered values are kept in memory only. Loggers of other libraries are not
covered.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable

REDACTED = "[REDACTED]"

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(bearer\s+)[^\s\"',;]+"), r"\1" + REDACTED),
    (re.compile(r"rhobat_[A-Za-z0-9]+"), REDACTED),
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]+"), REDACTED),
    (
        re.compile(
            r"(?i)((?:x-goog-signature|x-goog-credential|x-amz-signature|x-amz-credential"
            r"|signature|sig|token|access_token|api_key|apikey|key)=)[^&\s\"']+"
        ),
        r"\1" + REDACTED,
    ),
    (re.compile(r"(?i)(\"?authorization\"?\s*[:=]\s*\"?)[^\"\n]+"), r"\1" + REDACTED),
)

# Strings that look like credentials. Used to refuse writing fixtures that contain one.
TOKEN_LIKE = re.compile(
    r"rhobat_[A-Za-z0-9]{8,}|sk-ant-[A-Za-z0-9_\-]{8,}|(?i:x-goog-signature=[0-9a-f]{16,})"
    r"|(?i:bearer\s+(?!\[REDACTED\]|sandbox\b)[A-Za-z0-9._\-]{8,})"
)


class Token:
    """A secret string whose ``str``/``repr`` never reveal the value."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("token must be a non-empty string")
        self._value = value.strip()

    def reveal(self) -> str:
        """Return the raw value. Only the HTTP layer calls this."""
        return self._value

    def __repr__(self) -> str:
        return f"Token({REDACTED})"

    def __str__(self) -> str:
        return REDACTED

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Token) and other._value == self._value

    def __hash__(self) -> int:
        return hash(("Token", self._value))

    def __reduce__(self) -> tuple[object, ...]:
        raise TypeError("Token objects cannot be pickled")


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Replace known secret values and token-shaped substrings with ``[REDACTED]``."""
    out = text
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        out = out.replace(secret, REDACTED)
    for pattern, repl in _PATTERNS:
        out = pattern.sub(repl, out)
    return out


def contains_token_like(text: str) -> bool:
    """True when ``text`` contains something that looks like a live credential."""
    return TOKEN_LIKE.search(text) is not None


_REGISTERED: set[str] = set()


# Shorter values are not credentials (the sandbox accepts the word "sandbox"), and
# replacing them would garble ordinary log text.
MIN_SECRET_LENGTH = 12


def register_secret(value: str) -> None:
    """Have every :class:`RedactingFilter` replace ``value`` from now on."""
    if len(value.strip()) >= MIN_SECRET_LENGTH:
        _REGISTERED.add(value.strip())


class RedactingFilter(logging.Filter):
    """Logging filter that redacts secrets from the rendered message."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets = tuple(secrets)

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        record.msg = redact(message, (*self._secrets, *_REGISTERED))
        record.args = None
        return True


def redacting_logger(name: str) -> logging.Logger:
    """The logger ``name`` with a :class:`RedactingFilter` installed (once)."""
    logger = logging.getLogger(name)
    if not any(isinstance(f, RedactingFilter) for f in logger.filters):
        logger.addFilter(RedactingFilter())
    return logger
