"""Read-only Rho API client.

- Token comes from the environment (``RHO_API_TOKEN``) and is held in a :class:`Token`
  that never prints itself. It is never logged or written to disk.
- Every request is checked against the GET allow-list twice: before building the
  request, and in an ``httpx`` request hook, so nothing else can reach the network.
- Requests are paced with a token bucket (default 50 per minute, under Rho's documented
  ~60 per minute per token) and retried with capped exponential backoff and full jitter
  on 429, 500, 502, 503, 504 and transport errors. A positive ``Retry-After`` is honored.
- List endpoints are walked with the opaque ``next_page_token`` cursor. Cursors are never
  stored.
"""

from __future__ import annotations

import os
import random
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol, Self, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from tally import __version__
from tally.rho.models import (
    Account,
    Bill,
    Business,
    Counterparty,
    Expense,
    ProblemDetails,
    Statement,
    Transaction,
)
from tally.rho.redact import Token, redact, redacting_logger, register_secret
from tally.rho.routes import ForbiddenRouteError, check_route

logger = redacting_logger("tally.rho")

TOKEN_ENV = "RHO_API_TOKEN"  # noqa: S105 - environment variable name, not a secret
# The sandbox accepts any non-empty bearer token; this public placeholder is not a secret.
SANDBOX_TOKEN = "sandbox"  # noqa: S105
MAX_PAGE_SIZE = 100

M = TypeVar("M", bound=BaseModel)


class RhoEnvironment(StrEnum):
    SANDBOX = "sandbox"
    PRODUCTION = "production"


BASE_URLS: dict[RhoEnvironment, str] = {
    RhoEnvironment.SANDBOX: "https://rhoapi-sandbox.rho.co/api/v1",
    RhoEnvironment.PRODUCTION: "https://rhoapi.rho.co/api/v1",
}


# Errors ---------------------------------------------------------------------------------


class RhoError(Exception):
    """Base class for client errors. Messages are always redacted."""


class RhoConfigError(RhoError):
    """Missing or invalid configuration, such as no token for production."""


class RhoTransportError(RhoError):
    """Network failure after all retries."""


class RhoAPIError(RhoError):
    """The API returned an error status (RFC 9457 problem details when available)."""

    def __init__(
        self,
        status: int,
        title: str,
        detail: str | None = None,
        *,
        problem_type: str | None = None,
        request_id: str | None = None,
        path: str | None = None,
    ) -> None:
        self.status = status
        self.title = title
        self.detail = detail
        self.problem_type = problem_type
        self.request_id = request_id
        self.path = path
        parts = [f"Rho API error {status}: {title}"]
        if detail:
            parts.append(f"({detail})")
        if path:
            parts.append(f"on GET {path}")
        if request_id:
            parts.append(f"[request {request_id}]")
        super().__init__(redact(" ".join(parts)))


class RhoAuthError(RhoAPIError):
    """401 or 403: token missing, invalid, expired, or lacking a scope."""


class RhoNotFoundError(RhoAPIError):
    """404."""


class RhoRateLimitError(RhoAPIError):
    """429 after retries were exhausted."""


# Time and pacing ------------------------------------------------------------------------


class Clock(Protocol):
    def monotonic(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


class RateLimiter:
    """Token bucket: ``per_minute`` requests per minute, burst of ``burst``."""

    def __init__(self, per_minute: int, clock: Clock, burst: int = 1) -> None:
        if per_minute <= 0:
            raise ValueError("per_minute must be positive")
        self._interval = 60.0 / per_minute
        self._clock = clock
        self._capacity = float(max(1, burst))  # money-guard: ok - request count, not money
        self._tokens = self._capacity
        self._last = clock.monotonic()

    def acquire(self) -> None:
        now = self._clock.monotonic()
        self._tokens = min(self._capacity, self._tokens + (now - self._last) / self._interval)
        self._last = now
        if self._tokens < 1.0:
            wait = (1.0 - self._tokens) * self._interval
            self._clock.sleep(wait)
            self._tokens = 0.0
            self._last = self._clock.monotonic()
        else:
            self._tokens -= 1.0


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5
    base_delay: float = 0.5
    max_delay: float = 30.0
    max_retry_after: float = 120.0
    retry_statuses: frozenset[int] = field(
        default_factory=lambda: frozenset({429, 500, 502, 503, 504})
    )

    def backoff(self, attempt: int, rng: random.Random) -> float:
        """Full-jitter exponential backoff for retry number ``attempt`` (1-based)."""
        cap = min(self.max_delay, self.base_delay * (2 ** (attempt - 1)))
        return rng.uniform(0.0, cap)


def _parse_retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        seconds = int(value.strip())
    except ValueError:
        return None
    return float(seconds) if seconds >= 0 else None  # money-guard: ok - seconds, not money


# Client ---------------------------------------------------------------------------------


class RhoClient:
    """Read-only client. Use :meth:`from_env` in application code."""

    def __init__(
        self,
        token: Token,
        *,
        environment: RhoEnvironment = RhoEnvironment.SANDBOX,
        base_url: str | None = None,
        transport: httpx.BaseTransport | None = None,
        retry: RetryPolicy | None = None,
        requests_per_minute: int = 50,
        clock: Clock | None = None,
        rng: random.Random | None = None,
        timeout: float = 30.0,
    ) -> None:
        if not isinstance(token, Token):
            raise TypeError("token must be a tally.rho.redact.Token")
        self._token = token
        register_secret(token.reveal())
        self.environment = environment
        self.base_url = (base_url or BASE_URLS[environment]).rstrip("/")
        self._retry = retry or RetryPolicy()
        self._clock: Clock = clock or SystemClock()
        self._rng = rng or random.Random()  # noqa: S311 - jitter, not cryptography
        self._limiter = RateLimiter(requests_per_minute, self._clock)
        self._http = httpx.Client(
            base_url=self.base_url,
            transport=transport,
            timeout=timeout,
            headers={
                "Accept": "application/json",
                "User-Agent": f"tally-recon/{__version__}",
            },
            event_hooks={"request": [self._guard_request]},
        )

    @classmethod
    def from_env(
        cls,
        environment: RhoEnvironment = RhoEnvironment.SANDBOX,
        *,
        env: Mapping[str, str] | None = None,
        **kwargs: Any,
    ) -> RhoClient:
        """Build a client with the token from ``RHO_API_TOKEN``.

        For the sandbox, a missing token falls back to ``"sandbox"`` (the sandbox accepts any
        non-empty token). For production a token is required.
        """
        source = os.environ if env is None else env
        raw = (source.get(TOKEN_ENV) or "").strip()
        if not raw:
            if environment is RhoEnvironment.PRODUCTION:
                raise RhoConfigError(
                    f"{TOKEN_ENV} is not set. Create a read-only API Access Token in Rho "
                    "settings and export it, or use --sandbox."
                )
            raw = SANDBOX_TOKEN
        return cls(Token(raw), environment=environment, **kwargs)

    # Context management ---------------------------------------------------------------

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def __repr__(self) -> str:
        return f"RhoClient(environment={self.environment.value!r}, base_url={self.base_url!r})"

    # Low level ------------------------------------------------------------------------

    def _relative_path(self, url: httpx.URL) -> str:
        base_path = httpx.URL(self.base_url).path.rstrip("/")
        path = url.path
        if not path.startswith(base_path):
            raise ForbiddenRouteError(f"request outside the API base: {url.path}")
        return path[len(base_path) :] or "/"

    def _guard_request(self, request: httpx.Request) -> None:
        # Defense in depth: re-check the final request, whatever built it.
        if request.url.host != httpx.URL(self.base_url).host:
            raise ForbiddenRouteError(f"request to unexpected host {request.url.host}")
        check_route(request.method, self._relative_path(request.url))

    def _redact(self, text: str) -> str:
        return redact(text, [self._token.reveal()])

    def get_json(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        """GET ``path`` (relative to the base URL) and return decoded JSON."""
        check_route("GET", path)
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        attempt = 0
        while True:
            attempt += 1
            self._limiter.acquire()
            try:
                response = self._http.get(
                    path,
                    params=clean,
                    headers={"Authorization": f"Bearer {self._token.reveal()}"},
                )
            except ForbiddenRouteError:
                raise
            except httpx.TransportError as exc:
                if attempt >= self._retry.max_attempts:
                    raise RhoTransportError(
                        self._redact(f"GET {path} failed after {attempt} attempts: {exc}")
                    ) from None
                delay = self._retry.backoff(attempt, self._rng)
                logger.warning("transport error on GET %s; retrying in %.2fs", path, delay)
                self._clock.sleep(delay)
                continue

            if response.status_code < 400:
                try:
                    return response.json()
                except ValueError:
                    raise RhoAPIError(
                        response.status_code, "response body is not JSON", path=path
                    ) from None

            if (
                response.status_code in self._retry.retry_statuses
                and attempt < self._retry.max_attempts
            ):
                retry_delay = self._retry_delay(response, attempt)
                if retry_delay is not None:
                    logger.warning(
                        "GET %s returned %s; retrying in %.2fs",
                        path,
                        response.status_code,
                        retry_delay,
                    )
                    self._clock.sleep(retry_delay)
                    continue
            raise self._error_from(response, path)

    def _retry_delay(self, response: httpx.Response, attempt: int) -> float | None:
        backoff = self._retry.backoff(attempt, self._rng)
        if response.status_code != 429:
            return backoff
        retry_after = _parse_retry_after(response.headers.get("Retry-After"))
        if retry_after is None or retry_after == 0:
            # Zero means no fixed cooldown: back off with jitter instead of retrying at once.
            return backoff
        if retry_after > self._retry.max_retry_after:
            return None  # Give up and surface the error rather than block for minutes.
        return retry_after

    def _error_from(self, response: httpx.Response, path: str) -> RhoAPIError:
        request_id = response.headers.get("x-request-id")
        title = response.reason_phrase or "error"
        detail: str | None = None
        problem_type: str | None = None
        try:
            problem = ProblemDetails.model_validate(response.json())
            title, detail, problem_type = problem.title, problem.detail, problem.type
        except (ValueError, ValidationError):
            text = response.text.strip()
            if text:
                detail = self._redact(text[:200])
        title = self._redact(title)
        detail = self._redact(detail) if detail else None
        status = response.status_code
        cls: type[RhoAPIError] = RhoAPIError
        if status in (401, 403):
            cls = RhoAuthError
        elif status == 404:
            cls = RhoNotFoundError
        elif status == 429:
            cls = RhoRateLimitError
        return cls(
            status, title, detail, problem_type=problem_type, request_id=request_id, path=path
        )

    def paginate(
        self,
        path: str,
        item_key: str,
        params: Mapping[str, Any] | None = None,
        page_size: int = MAX_PAGE_SIZE,
    ) -> Iterator[Any]:
        """Yield raw items from every page of a list endpoint.

        Filters stay fixed for the whole walk: Rho binds cursors to the query that issued
        them. A repeated cursor raises instead of looping forever.
        """
        if not 1 <= page_size <= MAX_PAGE_SIZE:
            raise ValueError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        base = dict(params or {})
        base["page_size"] = page_size
        seen: set[str] = set()
        token: str | None = None
        while True:
            query = dict(base)
            if token is not None:
                query["page_token"] = token
            body = self.get_json(path, query)
            items = body.get(item_key)
            if not isinstance(items, list):
                raise RhoAPIError(200, f"response has no '{item_key}' list", path=path)
            yield from items
            page = body.get("page") or {}
            token = page.get("next_page_token")
            if token is None:
                return
            if token in seen:
                raise RhoAPIError(200, "pagination cursor repeated; stopping", path=path)
            seen.add(token)

    def _models(
        self, model: type[M], path: str, key: str, params: Mapping[str, Any] | None = None
    ) -> Iterator[M]:
        for raw in self.paginate(path, key, params):
            yield model.model_validate(raw)

    # Resources ------------------------------------------------------------------------

    def get_business(self) -> Business:
        return Business.model_validate(self.get_json("/business"))

    def list_accounts(self) -> list[Account]:
        return list(self._models(Account, "/accounts", "accounts"))

    def get_account(self, account_id: str) -> Account:
        return Account.model_validate(self.get_json(f"/accounts/{account_id}"))

    def iter_transactions(self, **filters: Any) -> Iterator[Transaction]:
        """Iterate all transactions matching Rho's list filters (see API notes)."""
        return self._models(Transaction, "/transactions", "transactions", filters)

    def get_transaction(self, transaction_id: str) -> Transaction:
        return Transaction.model_validate(self.get_json(f"/transactions/{transaction_id}"))

    def iter_statements(self, **filters: Any) -> Iterator[Statement]:
        return self._models(Statement, "/statements", "statements", filters)

    def iter_bills(self, **filters: Any) -> Iterator[Bill]:
        return self._models(Bill, "/ap/bills", "bills", filters)

    def iter_counterparties(self, **filters: Any) -> Iterator[Counterparty]:
        return self._models(Counterparty, "/ap/counterparties", "counterparties", filters)

    def iter_expenses(self, **filters: Any) -> Iterator[Expense]:
        return self._models(Expense, "/expenses", "expenses", filters)


ClientFactory = Callable[[], RhoClient]
