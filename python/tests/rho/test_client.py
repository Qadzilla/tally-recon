"""Client behavior: auth, retries, Retry-After, errors, pagination, redaction."""

from __future__ import annotations

import logging
import random
from collections.abc import Callable

import httpx
import pytest

from tally.rho.client import (
    RateLimiter,
    RetryPolicy,
    RhoAPIError,
    RhoAuthError,
    RhoClient,
    RhoConfigError,
    RhoEnvironment,
    RhoNotFoundError,
    RhoRateLimitError,
    RhoTransportError,
    _parse_retry_after,
)
from tally.rho.redact import Token
from tests.conftest import FakeClock, fake_secret

SECRET = fake_secret("rhobat_", "supersecretvalue0123456789")
Handler = Callable[[httpx.Request], httpx.Response]


def make_client(handler: Handler, clock: FakeClock, **kw: object) -> RhoClient:
    return RhoClient(
        Token(SECRET),
        transport=httpx.MockTransport(handler),
        clock=clock,
        rng=random.Random(0),
        **kw,  # type: ignore[arg-type]  # test helper forwards typed keyword arguments
    )


def problem(status: int, title: str, detail: str | None = None) -> httpx.Response:
    body: dict[str, object] = {"type": "1", "title": title, "status": status}
    if detail is not None:
        body["detail"] = detail
    return httpx.Response(status, json=body, headers={"content-type": "application/problem+json"})


def test_sends_bearer_and_user_agent(fake_clock: FakeClock) -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"id": "b", "legal_name": "Acme"})

    with make_client(handler, fake_clock) as client:
        assert client.get_business().legal_name == "Acme"
    assert seen[0].headers["Authorization"] == f"Bearer {SECRET}"
    assert seen[0].headers["User-Agent"].startswith("tally-recon/")
    assert seen[0].url.host == "rhoapi-sandbox.rho.co"


def test_from_env() -> None:
    sandbox = RhoClient.from_env(RhoEnvironment.SANDBOX, env={})
    assert sandbox.base_url.endswith("rhoapi-sandbox.rho.co/api/v1")
    assert SECRET not in repr(sandbox)
    prod = RhoClient.from_env(RhoEnvironment.PRODUCTION, env={"RHO_API_TOKEN": SECRET})
    assert prod.base_url == "https://rhoapi.rho.co/api/v1"
    assert SECRET not in repr(prod)
    with pytest.raises(RhoConfigError, match="RHO_API_TOKEN"):
        RhoClient.from_env(RhoEnvironment.PRODUCTION, env={"RHO_API_TOKEN": "  "})
    with pytest.raises(TypeError):
        RhoClient(SECRET)  # type: ignore[arg-type]  # raw strings are rejected on purpose


def test_retries_5xx_then_succeeds(fake_clock: FakeClock) -> None:
    responses = [
        problem(503, "Service Unavailable"),
        problem(500, "oops"),
        httpx.Response(200, json={"id": "b", "legal_name": "A"}),
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    client = make_client(handler, fake_clock)
    assert client.get_business().id == "b"
    backoffs = [s for s in fake_clock.sleeps if s > 0]
    assert len(backoffs) >= 2
    assert all(0 <= s <= 30 for s in backoffs)


def test_retry_after_positive_is_honored(fake_clock: FakeClock) -> None:
    responses = [
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(200, json={"id": "b", "legal_name": "A"}),
    ]
    client = make_client(lambda _r: responses.pop(0), fake_clock)
    client.get_business()
    assert 7.0 in fake_clock.sleeps


def test_retry_after_zero_uses_jittered_backoff(fake_clock: FakeClock) -> None:
    responses = [
        httpx.Response(429, headers={"Retry-After": "0"}),
        httpx.Response(200, json={"id": "b", "legal_name": "A"}),
    ]
    client = make_client(lambda _r: responses.pop(0), fake_clock, retry=RetryPolicy(base_delay=2.0))
    client.get_business()
    retry_sleeps = [s for s in fake_clock.sleeps if s not in (0.0,)]
    assert retry_sleeps
    assert all(0 <= s <= 2.0 for s in retry_sleeps)


def test_retry_after_too_long_gives_up(fake_clock: FakeClock) -> None:
    client = make_client(
        lambda _r: httpx.Response(429, headers={"Retry-After": "3600"}), fake_clock
    )
    with pytest.raises(RhoRateLimitError) as info:
        client.get_business()
    assert info.value.status == 429
    assert 3600.0 not in fake_clock.sleeps


def test_retries_exhausted_raises(fake_clock: FakeClock) -> None:
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        return problem(503, "Service Unavailable")

    client = make_client(handler, fake_clock, retry=RetryPolicy(max_attempts=3))
    with pytest.raises(RhoAPIError) as info:
        client.get_business()
    assert info.value.status == 503
    assert len(calls) == 3


def test_transport_error_retried_then_raised_and_redacted(fake_clock: FakeClock) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"boom Bearer {SECRET}")

    client = make_client(handler, fake_clock, retry=RetryPolicy(max_attempts=2))
    with pytest.raises(RhoTransportError) as info:
        client.get_business()
    assert SECRET not in str(info.value)
    assert "[REDACTED]" in str(info.value)


def test_transport_error_then_success(fake_clock: FakeClock) -> None:
    state = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        state["n"] += 1
        if state["n"] == 1:
            raise httpx.ReadTimeout("slow")
        return httpx.Response(200, json={"id": "b", "legal_name": "A"})

    assert make_client(handler, fake_clock).get_business().id == "b"


@pytest.mark.parametrize(
    ("status", "exc"),
    [(401, RhoAuthError), (403, RhoAuthError), (404, RhoNotFoundError), (400, RhoAPIError)],
)
def test_error_classes(fake_clock: FakeClock, status: int, exc: type[RhoAPIError]) -> None:
    client = make_client(lambda _r: problem(status, "Nope", "bad thing"), fake_clock)
    with pytest.raises(exc) as info:
        client.get_business()
    err = info.value
    assert err.status == status
    assert err.title == "Nope"
    assert err.detail == "bad thing"
    assert "GET /business" in str(err)


def test_error_message_redacts_token_echoed_by_server(fake_clock: FakeClock) -> None:
    client = make_client(
        lambda _r: problem(401, "Unauthorized", f"token {SECRET} revoked"), fake_clock
    )
    with pytest.raises(RhoAuthError) as info:
        client.get_business()
    text = f"{info.value} {info.value.detail} {info.value!r}"
    assert SECRET not in text


def test_plain_text_error_body(fake_clock: FakeClock) -> None:
    client = make_client(lambda _r: httpx.Response(404, text="404 page not found"), fake_clock)
    with pytest.raises(RhoNotFoundError) as info:
        client.get_business()
    assert info.value.detail == "404 page not found"


def test_non_json_success_body(fake_clock: FakeClock) -> None:
    client = make_client(lambda _r: httpx.Response(200, text="<html>"), fake_clock)
    with pytest.raises(RhoAPIError, match="not JSON"):
        client.get_business()


def test_token_absent_from_logs(fake_clock: FakeClock, caplog: pytest.LogCaptureFixture) -> None:
    responses = [problem(503, "x"), httpx.Response(200, json={"id": "b", "legal_name": "A"})]
    with caplog.at_level(logging.DEBUG):
        make_client(lambda _r: responses.pop(0), fake_clock).get_business()
    assert SECRET not in caplog.text


def _paged_handler(
    pages: dict[str | None, dict[str, object]], seen: list[httpx.Request]
) -> Handler:
    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=pages[req.url.params.get("page_token")])

    return handler


def test_paginate_walks_cursor_and_keeps_filters(fake_clock: FakeClock) -> None:
    pages: dict[str | None, dict[str, object]] = {
        None: {"items": [1, 2], "page": {"next_page_token": "c1"}},
        "c1": {"items": [3], "page": {"next_page_token": "c2"}},
        "c2": {"items": [], "page": {"next_page_token": None}},
    }
    seen: list[httpx.Request] = []
    client = make_client(_paged_handler(pages, seen), fake_clock)
    assert list(client.paginate("/accounts", "items", {"status": "settled"}, page_size=2)) == [
        1,
        2,
        3,
    ]
    assert [r.url.params.get("status") for r in seen] == ["settled"] * 3
    assert [r.url.params.get("page_size") for r in seen] == ["2"] * 3


def test_paginate_detects_repeated_cursor(fake_clock: FakeClock) -> None:
    pages: dict[str | None, dict[str, object]] = {
        None: {"items": [1], "page": {"next_page_token": "c1"}},
        "c1": {"items": [2], "page": {"next_page_token": "c1"}},
    }
    client = make_client(_paged_handler(pages, []), fake_clock)
    with pytest.raises(RhoAPIError, match="repeated"):
        list(client.paginate("/accounts", "items"))


def test_paginate_validates_inputs(fake_clock: FakeClock) -> None:
    client = make_client(
        lambda _r: httpx.Response(200, json={"page": {"next_page_token": None}}), fake_clock
    )
    with pytest.raises(ValueError, match="page_size"):
        list(client.paginate("/accounts", "items", page_size=101))
    with pytest.raises(RhoAPIError, match="no 'items' list"):
        list(client.paginate("/accounts", "items"))


def test_rate_limiter_paces_requests(fake_clock: FakeClock) -> None:
    limiter = RateLimiter(60, fake_clock)
    for _ in range(5):
        limiter.acquire()
    # First call uses the initial token; the next four wait about one second each.
    assert sum(fake_clock.sleeps) == pytest.approx(4.0)
    with pytest.raises(ValueError, match="positive"):
        RateLimiter(0, fake_clock)


def test_parse_retry_after() -> None:
    assert _parse_retry_after("5") == 5.0
    assert _parse_retry_after(" 0 ") == 0.0
    assert _parse_retry_after("-1") is None
    assert _parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT") is None
    assert _parse_retry_after(None) is None


def test_client_token_is_redacted_from_tally_logs(caplog: pytest.LogCaptureFixture) -> None:
    """A token in a shape no pattern knows is still redacted once a client holds it."""
    odd = "custom-format-token-7f3e9a1b2c"
    unused = httpx.MockTransport(lambda _r: httpx.Response(500))
    with RhoClient(Token(odd), transport=unused), caplog.at_level(logging.INFO, logger="tally.rho"):
        logging.getLogger("tally.rho").warning("echoed %s", odd)
    assert odd not in caplog.text
