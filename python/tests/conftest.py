"""Shared fixtures. No test may touch the network; this module enforces it."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "fixtures"
CASSETTES = FIXTURES / "rho" / "cassettes"
SPEC_PATH = FIXTURES / "rho" / "openapi.yaml"


def fake_secret(prefix: str, suffix: str) -> str:
    """Build a fake credential at runtime so the repo's secret scanner never sees one."""
    return prefix + suffix


class FakeClock:
    """Deterministic clock: sleeping advances time instantly and is recorded."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += max(0.0, seconds)


@pytest.fixture
def fake_clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(autouse=True)
def _no_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Block outbound sockets unless the test is marked ``sandbox``."""
    if request.node.get_closest_marker("sandbox"):
        yield
        return
    real_connect = socket.socket.connect

    def guarded(self: socket.socket, address: object) -> None:
        if (
            isinstance(address, tuple)
            and address
            and address[0] not in ("127.0.0.1", "::1", "localhost")
        ):
            raise RuntimeError(f"network access blocked in tests: {address!r}")
        real_connect(self, address)  # type: ignore[arg-type]  # socket.connect accepts tuple|str

    monkeypatch.setattr(socket.socket, "connect", guarded)
    yield
