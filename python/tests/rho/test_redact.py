from __future__ import annotations

import logging
import pickle

import pytest

from tally.rho.redact import (
    REDACTED,
    RedactingFilter,
    Token,
    contains_token_like,
    redact,
    redacting_logger,
    register_secret,
)
from tests.conftest import fake_secret

SECRET = fake_secret("rhobat_", "4f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c")


def test_token_never_prints() -> None:
    t = Token(SECRET)
    assert SECRET not in repr(t)
    assert SECRET not in str(t)
    assert SECRET not in f"{t}"
    assert SECRET not in f"{[t]}"
    assert t.reveal() == SECRET
    assert t == Token(SECRET)
    assert t != SECRET
    assert hash(t) == hash(Token(SECRET))
    with pytest.raises(TypeError):
        pickle.dumps(t)
    with pytest.raises(ValueError, match="non-empty"):
        Token("  ")


@pytest.mark.parametrize(
    "text",
    [
        f"Authorization: Bearer {SECRET}",
        f"bearer {SECRET} trailing",
        f"token is {SECRET}",
        "key " + fake_secret("sk-ant-", "api03-abcdefghijklmnop") + " in text",
        "https://x/y.pdf?X-Goog-"
        + fake_secret("Signature=", "abcdef0123456789abcdef")
        + "&X-Goog-Credential=svc%40p",
        '{"authorization": "' + fake_secret("Bearer ", "abc.def.ghi") + '"}',
        "url?access_token=zzz&other=1",
    ],
)
def test_redact_patterns(text: str) -> None:
    out = redact(text)
    assert REDACTED in out
    for fragment in (SECRET, "sk-ant-api03", "abcdef0123456789abcdef", "abc.def.ghi", "zzz"):
        assert fragment not in out


def test_redact_known_secret_without_pattern() -> None:
    assert redact("value plainsecret123 here", ["plainsecret123"]) == f"value {REDACTED} here"
    assert redact("nothing here", ["", "absent"]) == "nothing here"


def test_contains_token_like() -> None:
    assert contains_token_like(SECRET)
    assert contains_token_like("Bearer " + fake_secret("abcd", "efgh12345"))
    assert not contains_token_like("Bearer sandbox")
    assert not contains_token_like(f"Bearer {REDACTED}")
    assert not contains_token_like("ordinary text 12345")


def test_logging_filter(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("tally.test.redact")
    logger.addFilter(RedactingFilter(["plain-secret"]))
    with caplog.at_level(logging.INFO, logger="tally.test.redact"):
        logger.info("calling with %s and %s", "plain-secret", f"Bearer {SECRET}")
    assert "plain-secret" not in caplog.text
    assert SECRET not in caplog.text
    assert REDACTED in caplog.text


def test_tally_loggers_redact_registered_secrets(caplog: pytest.LogCaptureFixture) -> None:
    """The filter is installed on the loggers Tally writes to, not only available."""
    from tally.ai import phrase  # noqa: PLC0415 - importing installs the tally.ai filter
    from tally.rho import client  # noqa: PLC0415 - importing installs the tally.rho filter

    plain = "0123456789abcdefPLAIN"  # matches no token pattern: only registration catches it
    register_secret(plain)
    with caplog.at_level(logging.INFO):
        client.logger.warning("retrying with %s", plain)
        phrase.log.warning("model said %s and Bearer %s", plain, SECRET)
    assert plain not in caplog.text
    assert SECRET not in caplog.text
    assert caplog.text.count(REDACTED) == 3


def test_short_values_are_not_registered(caplog: pytest.LogCaptureFixture) -> None:
    register_secret("sandbox")
    logger = redacting_logger("tally.test.short")
    with caplog.at_level(logging.INFO, logger="tally.test.short"):
        logger.info("using the sandbox")
    assert "using the sandbox" in caplog.text
    assert redacting_logger("tally.test.short").filters == logger.filters
    assert len(logger.filters) == 1
