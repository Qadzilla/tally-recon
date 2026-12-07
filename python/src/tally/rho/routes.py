"""The GET-only route allow-list.

Tally is read-only. The client checks every request against this list before any network
I/O, and a transport-level hook checks again, so a bug in a caller cannot reach a write
endpoint. Only the read routes Tally actually uses are listed (least privilege); every
other route, including other GET routes in the Rho spec, is refused.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

ALLOWED_METHOD = "GET"

# Path templates relative to the API base (``/api/v1``).
ALLOWED_ROUTES: tuple[str, ...] = (
    "/business",
    "/accounts",
    "/accounts/{account_id}",
    "/transactions",
    "/transactions/{id}",
    "/statements",
    "/statements/{id}",
    "/ap/bills",
    "/ap/bills/{bill_id}",
    "/ap/counterparties",
    "/ap/counterparties/{counterparty_id}",
    "/expenses",
    "/expenses/{expense_id}",
)

# Path parameter values: identifiers only. No slashes, dots-only segments or encoding.
_PARAM_VALUE = r"[A-Za-z0-9][A-Za-z0-9_\-]{0,127}"


class ForbiddenRouteError(PermissionError):
    """Raised when code tries to call a route outside the read-only allow-list."""


@dataclass(frozen=True)
class Route:
    template: str
    pattern: re.Pattern[str]


def _compile(template: str) -> Route:
    parts = re.split(r"\{[a-z_]+\}", template)
    regex = _PARAM_VALUE.join(re.escape(p) for p in parts)
    return Route(template=template, pattern=re.compile(f"^{regex}$"))


_COMPILED: tuple[Route, ...] = tuple(_compile(t) for t in ALLOWED_ROUTES)


def check_route(method: str, path: str) -> str:
    """Return the matching template, or raise ``ForbiddenRouteError``.

    ``path`` is relative to the API base and must not contain a query string.
    """
    if method.upper() != ALLOWED_METHOD:
        raise ForbiddenRouteError(f"Tally is read-only: {method.upper()} is not allowed")
    if "?" in path or "#" in path or "%" in path or "\\" in path:
        raise ForbiddenRouteError(f"path must not contain query, fragment or escapes: {path!r}")
    for route in _COMPILED:
        if route.pattern.match(path):
            return route.template
    raise ForbiddenRouteError(f"GET {path} is not in Tally's read-only allow-list")
