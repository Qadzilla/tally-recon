"""Record and replay HTTP interactions for tests and offline demos.

A cassette is a JSON file: ``{"schema_version": "1.0", "interactions": [...]}``. Each
interaction stores the request method, path and sorted query parameters, and the response
status, content type and decoded body. Request headers are never stored, so the bearer
token cannot end up in a cassette. Response bodies are scrubbed of signed-URL query
strings, and a cassette that still contains anything token-like is refused.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from tally.rho.redact import contains_token_like, redact

CASSETTE_SCHEMA_VERSION = "1.0"


class CassetteError(RuntimeError):
    """Raised for missing interactions or unsafe cassette contents."""


def _key(method: str, path: str, params: list[tuple[str, str]]) -> str:
    query = "&".join(f"{k}={v}" for k, v in sorted(params))
    return f"{method.upper()} {path}?{query}"


def _scrub(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items()}
    return value


@dataclass
class Interaction:
    method: str
    path: str
    params: list[tuple[str, str]]
    status: int
    content_type: str
    body: Any
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return _key(self.method, self.path, self.params)

    def to_json(self) -> dict[str, Any]:
        return {
            "request": {"method": self.method, "path": self.path, "params": self.params},
            "response": {
                "status": self.status,
                "content_type": self.content_type,
                "headers": self.headers,
                "body": self.body,
            },
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Interaction:
        req, resp = data["request"], data["response"]
        return cls(
            method=req["method"],
            path=req["path"],
            params=[(str(k), str(v)) for k, v in req["params"]],
            status=int(resp["status"]),
            content_type=resp["content_type"],
            body=resp["body"],
            headers=dict(resp.get("headers") or {}),
        )


# Headers kept in cassettes: none of them can carry credentials.
_KEPT_HEADERS = ("retry-after", "x-request-id")


class RecordingTransport(httpx.BaseTransport):
    """Pass requests to ``inner`` and keep a scrubbed copy of every interaction."""

    def __init__(self, inner: httpx.BaseTransport, base_path: str) -> None:
        self._inner = inner
        self._base_path = base_path.rstrip("/")
        self.interactions: list[Interaction] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        response = self._inner.handle_request(request)
        response.read()
        ctype = response.headers.get("content-type", "")
        try:
            body: Any = response.json()
        except ValueError:
            body = response.text
        path = request.url.path[len(self._base_path) :]
        params = sorted((k, v) for k, v in request.url.params.multi_items())
        headers = {h: response.headers[h] for h in _KEPT_HEADERS if h in response.headers}
        self.interactions.append(
            Interaction(
                method=request.method,
                path=path,
                params=params,
                status=response.status_code,
                content_type=ctype.split(";")[0],
                body=_scrub(body),
                headers=headers,
            )
        )
        return response

    def save(self, path: Path) -> None:
        payload = {
            "schema_version": CASSETTE_SCHEMA_VERSION,
            "interactions": [i.to_json() for i in self.interactions],
        }
        text = json.dumps(payload, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
        if contains_token_like(text):
            raise CassetteError(f"refusing to write {path}: cassette contains a token-like string")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


class ReplayTransport(httpx.BaseTransport):
    """Serve responses from cassettes. Unknown requests raise :class:`CassetteError`."""

    def __init__(self, interactions: list[Interaction], base_path: str) -> None:
        self._base_path = base_path.rstrip("/")
        self._by_key: dict[str, Interaction] = {}
        for i in interactions:
            self._by_key.setdefault(i.key, i)
        self.requests: list[httpx.Request] = []

    @classmethod
    def from_files(cls, paths: list[Path], base_path: str) -> ReplayTransport:
        interactions: list[Interaction] = []
        for p in paths:
            data = json.loads(p.read_text(encoding="utf-8"))
            if data.get("schema_version") != CASSETTE_SCHEMA_VERSION:
                raise CassetteError(f"{p}: unsupported cassette schema_version")
            interactions.extend(Interaction.from_json(d) for d in data["interactions"])
        return cls(interactions, base_path)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path[len(self._base_path) :]
        params = [(k, v) for k, v in request.url.params.multi_items()]
        key = _key(request.method, path, params)
        found = self._by_key.get(key)
        if found is None:
            raise CassetteError(f"no recorded interaction for {key}")
        headers = {"content-type": found.content_type, **found.headers}
        if isinstance(found.body, str):
            return httpx.Response(found.status, headers=headers, text=found.body)
        return httpx.Response(found.status, headers=headers, json=found.body)
