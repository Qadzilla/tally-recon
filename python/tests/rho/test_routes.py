"""The GET-only allow-list, checked against every operation in the Rho spec."""

from __future__ import annotations

import re

import httpx
import pytest
import yaml

from tally.rho.client import RhoClient
from tally.rho.redact import Token
from tally.rho.routes import ALLOWED_ROUTES, ForbiddenRouteError, check_route
from tests.conftest import SPEC_PATH, FakeClock

WRITE_METHODS = ("post", "put", "patch", "delete")


def _spec_operations() -> list[tuple[str, str]]:
    spec = yaml.safe_load(SPEC_PATH.read_text())
    ops = []
    for path, item in spec["paths"].items():
        for method in item:
            if method in ("get", *WRITE_METHODS):
                ops.append((method.upper(), path))
    return ops


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "abc-123", path)


def test_every_spec_write_operation_is_refused() -> None:
    writes = [(m, p) for m, p in _spec_operations() if m.lower() in WRITE_METHODS]
    assert len(writes) == 13
    for method, path in writes:
        with pytest.raises(ForbiddenRouteError, match="read-only"):
            check_route(method, _concrete(path))


def test_get_allowed_only_for_allow_listed_spec_routes() -> None:
    spec_gets = {p for m, p in _spec_operations() if m == "GET"}
    # Every allow-listed template must be a real GET route in the spec.
    assert set(ALLOWED_ROUTES) <= spec_gets
    for path in spec_gets:
        if path in ALLOWED_ROUTES:
            assert check_route("GET", _concrete(path)) == path
        else:
            with pytest.raises(ForbiddenRouteError, match="allow-list"):
                check_route("GET", _concrete(path))


@pytest.mark.parametrize(
    "path",
    [
        "/accounts/../transfers",
        "/accounts/a/b",
        "/accounts/",
        "/accounts?x=1",
        "/accounts/%2e%2e",
        "/transactions/abc/note",
        "/transfers",
        "/accounts/" + "a" * 200,
        "/accounts\\x",
    ],
)
def test_malformed_or_traversal_paths_refused(path: str) -> None:
    with pytest.raises(ForbiddenRouteError):
        check_route("GET", path)


def test_client_refuses_write_before_any_io(fake_clock: FakeClock) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={})

    client = RhoClient(Token("t"), transport=httpx.MockTransport(handler), clock=fake_clock)
    with pytest.raises(ForbiddenRouteError):
        client.get_json("/transfers")
    # Even bypassing get_json, the request hook blocks writes on the raw httpx client.
    with pytest.raises(ForbiddenRouteError):
        client._http.post("/transfers", json={})
    with pytest.raises(ForbiddenRouteError):
        client._http.get("https://evil.example.com/api/v1/accounts")
    with pytest.raises(ForbiddenRouteError):
        client._http.get("https://rhoapi-sandbox.rho.co/other/accounts")
    assert calls == []
