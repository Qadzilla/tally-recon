"""The /v1 HTTP API, through FastAPI's test client on real demo workspaces."""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tally.ai.provider import OfflineProvider
from tally.api.app import UNPROCESSABLE, app_from_env, create_app, stabilize_openapi
from tally.api.pagination import CursorError, decode_cursor, encode_cursor, paginate
from tally.api.schemas import API_SCHEMA_VERSION
from tally.demo import create_demo
from tests.conftest import REPO_ROOT


@pytest.fixture(scope="module")
def demo_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("api")
    create_demo(root).run()
    return root


@pytest.fixture(scope="module")
def client(demo_root: Path) -> TestClient:
    return TestClient(create_app(demo_root, provider=OfflineProvider()))


@pytest.fixture
def writable(demo_root: Path, tmp_path: Path) -> TestClient:
    root = tmp_path / "demo"
    shutil.copytree(demo_root, root)
    return TestClient(create_app(root, provider=OfflineProvider()))


def ok(client: TestClient, path: str, **params: Any) -> dict[str, Any]:
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    assert body["schema_version"] == API_SCHEMA_VERSION
    return body


def error(response: Any, status: int, code: str) -> str:
    assert response.status_code == status, response.text
    body = response.json()
    assert body["error"]["code"] == code
    message: str = body["error"]["message"]
    return message


def test_health(client: TestClient) -> None:
    data = ok(client, "/v1/health")["data"]
    assert data == {"status": "ok", "version": data["version"], "workspace": True,
                    "report": True, "read_only": False, "ai_provider": "offline"}  # fmt: skip


def test_reconciliation_summary_balances(client: TestClient) -> None:
    body = ok(client, "/v1/reconciliation")
    assert body["next_cursor"] is None
    data = body["data"]
    assert data["balanced"] is True
    assert {s["name"] for s in data["sources"]} == {"gl", "bills", "receipts"}
    for s in data["sources"]:
        assert all(t["balanced"] for t in s["totals"])
        assert s["matches"] == sum(s["by_status"].values())


def test_cursor_pagination_walks_every_item_once(client: TestClient) -> None:
    total = ok(client, "/v1/reconciliation/matches", source="bills", limit=1)["total"]
    seen: list[str] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"source": "bills", "limit": 40}
        if cursor:
            params["cursor"] = cursor
        body = ok(client, "/v1/reconciliation/matches", **params)
        seen += [m["id"] for m in body["data"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == total


def test_filters(client: TestClient) -> None:
    review = ok(client, "/v1/review", source="gl", limit=5)
    assert {m["status"] for m in review["data"]} == {"needs_review"}
    same = ok(client, "/v1/reconciliation/matches", source="gl", status="needs_review")
    assert same["total"] == review["total"]
    exact = ok(client, "/v1/reconciliation/matches", tier="exact", limit=3)
    assert {m["tier"] for m in exact["data"]} == {"exact"}
    bank = ok(client, "/v1/reconciliation/unmatched-bank", source="receipts")
    assert {u["source"] for u in bank["data"]} == {"receipts"}
    records = ok(client, "/v1/reconciliation/unmatched-records")
    assert records["total"] > 0


def test_cursor_errors(client: TestClient) -> None:
    first = ok(client, "/v1/reconciliation/matches", limit=2)
    other = client.get("/v1/reconciliation/matches",
                       params={"cursor": first["next_cursor"], "source": "gl"})  # fmt: skip
    assert "different filters" in error(other, 400, "invalid_cursor")
    garbage = client.get("/v1/reconciliation/matches", params={"cursor": "not-a-cursor"})
    error(garbage, 400, "invalid_cursor")
    too_big = client.get("/v1/alerts", params={"limit": 1000})
    assert too_big.status_code == 422


def test_stale_cursor_after_a_new_run(writable: TestClient) -> None:
    first = ok(writable, "/v1/review", limit=1)
    match_id = first["data"][0]["id"]
    accepted = writable.post(f"/v1/review/{match_id}/accept", json={"note": "checked"})
    assert accepted.status_code == 200, accepted.text
    stale = writable.get("/v1/review", params={"limit": 1, "cursor": first["next_cursor"]})
    error(stale, 409, "stale_cursor")


def test_review_decisions_persist(writable: TestClient) -> None:
    queue = ok(writable, "/v1/review", limit=2)
    first, second = (m["id"] for m in queue["data"])
    accepted = writable.post(f"/v1/review/{first}/accept", json={"note": "invoice matches"})
    data = accepted.json()["data"]
    assert data["decision"]["verdict"] == "accept"
    assert data["decision"]["note"] == "invoice matches"
    assert data["summary"]["decisions"] == {"accept": 1}
    rejected = writable.post(f"/v1/review/{second}/reject")
    assert rejected.status_code == 200
    after = ok(writable, "/v1/review", limit=200)
    assert after["total"] == queue["total"] - 2
    accepted_now = ok(writable, "/v1/reconciliation/matches", limit=200, status="accepted")
    statuses = {m["id"]: m["status"] for m in accepted_now["data"]}
    assert statuses == {first: "accepted"}
    decisions = ok(writable, "/v1/decisions")
    verdicts = {d["match_id"]: d["verdict"] for d in decisions["data"]}
    assert verdicts == {first: "accept", second: "reject"}
    verify = ok(writable, "/v1/audit/verify")["data"]
    assert verify["ok"] is True
    missing = writable.post("/v1/review/m_0000000000000000/accept")
    error(missing, 404, "match_not_found")


def test_decision_on_a_stale_report_is_refused(demo_root: Path, tmp_path: Path) -> None:
    root = tmp_path / "demo"
    shutil.copytree(demo_root, root)
    client = TestClient(create_app(root, provider=OfflineProvider()))
    match_id = ok(client, "/v1/review", limit=1)["data"][0]["id"]
    gl = root / "books" / "gl.csv"
    gl.write_text(gl.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    message = error(client.post(f"/v1/review/{match_id}/accept"), 409, "stale_report")
    assert "tally reconcile" in message
    assert ok(client, "/v1/decisions")["data"] == []


def test_read_only_refuses_decisions(demo_root: Path) -> None:
    client = TestClient(create_app(demo_root, provider=OfflineProvider(), read_only=True))
    match_id = ok(client, "/v1/review", limit=1)["data"][0]["id"]
    error(client.post(f"/v1/review/{match_id}/accept"), 403, "read_only")
    assert ok(client, "/v1/health")["data"]["read_only"] is True


def test_alerts_transactions_brief_ask(client: TestClient) -> None:
    alerts = ok(client, "/v1/alerts", severity="high", limit=5)
    assert {a["severity"] for a in alerts["data"]} == {"high"}
    dupes = ok(client, "/v1/alerts", type="duplicate_charge")
    assert dupes["total"] > 0
    txns = ok(client, "/v1/transactions", vendor="Notion", direction="out", start="2026-10-01",
              end="2026-10-31")  # fmt: skip
    assert txns["total"] > 0
    assert all(t["counterparty"] == "Notion" and t["amount_cents"] < 0 for t in txns["data"])
    dates = [t["date"] for t in ok(client, "/v1/transactions", limit=20)["data"]]
    assert dates == sorted(dates, reverse=True)
    error(client.get("/v1/transactions", params={"category": "Snacks"}), 422, "invalid_filter")
    brief = ok(client, "/v1/brief")["data"]
    assert brief["facts"]["cash_total_cents"] > 0
    assert brief["markdown"].startswith("# Weekly brief")
    answer = client.post(
        "/v1/ask", json={"question": "How much did we spend on Notion in October 2026?"}
    )
    assert answer.status_code == 200
    assert answer.json()["data"]["citations"]
    assert client.post("/v1/ask", json={"question": ""}).status_code == 422


def test_missing_workspace_and_report(tmp_path: Path) -> None:
    empty = TestClient(create_app(tmp_path / "none", provider=OfflineProvider()))
    error(empty.get("/v1/reconciliation"), 404, "workspace_not_ready")
    assert ok(empty, "/v1/health")["data"]["workspace"] is False
    create_demo(tmp_path / "fresh")
    fresh = TestClient(create_app(tmp_path / "fresh", provider=OfflineProvider()))
    error(fresh.get("/v1/review"), 404, "no_report")
    assert ok(fresh, "/v1/alerts")["total"] > 0


def test_cors(demo_root: Path) -> None:
    client = TestClient(create_app(demo_root, cors_origins=["http://localhost:3000"]))
    allowed = client.get("/v1/health", headers={"Origin": "http://localhost:3000"})
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:3000"
    other = client.get("/v1/health", headers={"Origin": "https://example.com"})
    assert "access-control-allow-origin" not in other.headers


def test_app_from_env_builds_a_read_only_demo(tmp_path: Path) -> None:
    app = app_from_env({"TALLY_DEMO": "1", "TALLY_READ_ONLY": "true",
                        "TALLY_DIR": str(tmp_path), "TALLY_AI": "offline"})  # fmt: skip
    client = TestClient(app)
    health = ok(client, "/v1/health")["data"]
    assert health["report"] is True
    assert health["read_only"] is True
    assert health["ai_provider"] == "offline"
    plain = TestClient(app_from_env({"TALLY_DIR": str(tmp_path / "nothing")}))
    assert ok(plain, "/v1/health")["data"]["workspace"] is False


def test_pagination_helpers() -> None:
    items = list(range(5))
    page, nxt = paginate(items, cursor=None, limit=2, version="abc", filters={"x": 1})
    assert page == [0, 1]
    assert nxt is not None
    assert decode_cursor(nxt, "abc", {"x": 1}) == 2
    with pytest.raises(CursorError) as stale:
        decode_cursor(nxt, "abd", {"x": 1})
    assert stale.value.stale
    last, end = paginate(items, cursor=encode_cursor(4, "abc", {}), limit=2, version="abc",
                         filters={})  # fmt: skip
    assert (last, end) == ([4], None)
    with pytest.raises(CursorError):
        decode_cursor(encode_cursor(-1, "abc", {}), "abc", {})


def test_openapi_422_description_does_not_depend_on_python_version(tmp_path: Path) -> None:
    spec = create_app(tmp_path).openapi()
    descriptions = {
        op["responses"]["422"]["description"]
        for ops in spec["paths"].values()
        for op in ops.values()
        if "422" in op.get("responses", {})
    }
    assert descriptions == {UNPROCESSABLE}
    # The cached schema is returned on later calls, already stabilized.
    assert create_app(tmp_path).openapi() == spec
    # And the helper rewrites whatever phrase the running Python supplies.
    raw = {
        "paths": {"/x": {"post": {"responses": {"422": {"description": "Unprocessable Entity"}}}}}
    }
    assert stabilize_openapi(raw)["paths"]["/x"]["post"]["responses"]["422"]["description"] == (
        UNPROCESSABLE
    )


def test_openapi_file_is_current() -> None:
    script = REPO_ROOT / "scripts" / "export_openapi.py"
    spec = importlib.util.spec_from_file_location("export_openapi", script)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.TARGET.read_text() == module.render(), "run scripts/export_openapi.py"


def test_today_watermark_round_trip(client: TestClient) -> None:
    first = ok(client, "/v1/today")["data"]
    assert first["since"]["first_visit"] is True
    assert first["since"]["count"] > 0
    assert first["needs_review"] == ok(client, "/v1/review")["total"]
    assert first["cash_total_cents"] == ok(client, "/v1/brief")["data"]["facts"]["cash_total_cents"]
    again = ok(client, "/v1/today", since=first["watermark"])["data"]
    assert again["since"]["first_visit"] is False
    assert again["since"]["count"] == 0
    assert again["since"]["alert_count"] == 0


def test_today_rejects_a_malformed_since(client: TestClient) -> None:
    response = client.get("/v1/today", params={"since": "yesterday-ish"})
    assert response.status_code == 422


def test_subscriptions(client: TestClient) -> None:
    data = ok(client, "/v1/subscriptions")["data"]
    subs = data["subscriptions"]
    assert data["active_count"] == len(subs) > 0
    usd = [s for s in subs if s["currency"] == data["currency"]]
    assert data["monthly_cents"] == sum(s["monthly_cents"] for s in usd)
    assert data["annual_cents"] == 12 * data["monthly_cents"]
    assert all(s["next_expected"] > data["as_of"] for s in subs)
    assert [s["monthly_cents"] for s in subs] == sorted((s["monthly_cents"] for s in subs),
                                                        reverse=True)  # fmt: skip
    # Daily ad spend is recurring but not a subscription.
    assert "Google Ads" not in {s["vendor"] for s in subs}


def test_budgets_read_and_set(client: TestClient, writable: TestClient) -> None:
    data = ok(client, "/v1/budgets")["data"]
    assert data["month"] == data["months"][0]
    assert data["budgets"], "the demo workspace ships with budgets"
    assert data["limit_cents"] == sum(b["limit_cents"] for b in data["budgets"])
    earlier = ok(client, "/v1/budgets", month=data["months"][1])["data"]
    assert earlier["complete"] is True

    category = data["unbudgeted"][0]["category"]
    response = writable.post("/v1/budgets", json={"category": category, "monthly_cents": 123400})
    assert response.status_code == 200, response.text
    row = next(b for b in response.json()["data"]["budgets"] if b["category"] == category)
    assert row["limit_cents"] == 123400
    response = writable.post("/v1/budgets", json={"category": category, "monthly_cents": None})
    assert category in {b["category"] for b in response.json()["data"]["unbudgeted"]}
    events = writable.get("/v1/audit/verify").json()["data"]
    assert events["ok"] is True, events

    error(writable.post("/v1/budgets", json={"category": "Money in", "monthly_cents": 100}),
          422, "invalid_budget")  # fmt: skip
    assert writable.post("/v1/budgets", json={"category": "Travel", "monthly_cents": 0}
                         ).status_code == 422  # fmt: skip
    error(client.get("/v1/budgets", params={"month": "1999-01"}), 422, "invalid_budget")
    assert client.get("/v1/budgets", params={"month": "June"}).status_code == 422


def test_read_only_refuses_budget_changes(demo_root: Path) -> None:
    client = TestClient(create_app(demo_root, provider=OfflineProvider(), read_only=True))
    error(client.post("/v1/budgets", json={"category": "Travel", "monthly_cents": 100}),
          403, "read_only")  # fmt: skip
