"""Local HTTP API for the dashboard: versioned under ``/v1``, cursor-paginated.

Every response is an envelope ``{schema_version, data, next_cursor}``; list endpoints
add ``total``. Errors are ``{schema_version, error: {code, message}}``. The only writes
are changes to the local workspace (never to Rho or any bank): review decisions, budget
limits, settings and imported bank statements. Each is audited, and all are refused
when the server runs read-only, as the hosted demo does.

Run with ``tally serve``. For hosting, ``app_from_env`` builds the app from environment
variables (see docs/deploy.md).
"""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from tally import __version__
from tally.ai.brief import render_brief
from tally.ai.provider import LLMProvider, make_provider
from tally.ai.qa import ask as ask_question
from tally.ai.tools import ToolError, parse_filters, select
from tally.api.pagination import DEFAULT_LIMIT, MAX_LIMIT, CursorError, paginate
from tally.api.schemas import (
    AnswerOut,
    AskRequest,
    BriefOut,
    BudgetRequest,
    CategoryRequest,
    DecisionRequest,
    DecisionResult,
    Envelope,
    ErrorEnvelope,
    Health,
    ImportOut,
    ImportRequest,
    NicknameRequest,
    Page,
    PinRequest,
    ProfileRequest,
    ReconSummary,
    RuleRequest,
    SettingsOut,
    SourceSummary,
    TransactionOut,
    VerifyOut,
)
from tally.api.settings_view import data_kind, settings_view
from tally.demo import create_demo
from tally.ingest.statement import StatementError, import_statement
from tally.insights.alerts import Alert, detect_alerts
from tally.insights.budgets import (
    BUDGETS_FILE,
    BudgetError,
    BudgetsFacts,
    compute_budgets,
    load_budgets,
    set_budget,
)
from tally.insights.metrics import compute_brief
from tally.insights.pinned import PinnedFacts, answer_pinned, clean, with_pin, without_pin
from tally.insights.subscriptions import SubscriptionsFacts, compute_subscriptions, main_currency
from tally.insights.today import TodayFacts, compute_today
from tally.reconcile.decisions import Decision, DecisionError, Verdict, latest
from tally.reconcile.model import Match, MatchStatus, ReconReport, UnmatchedBank, UnmatchedRecord
from tally.service import WorkspaceReader
from tally.settings import (
    Settings,
    SettingsError,
    add_rule,
    load_own_rules,
    remove_rule,
    save_rules,
    save_settings,
)
from tally.snapshot import SnapshotError
from tally.workspace import StaleReportError, WorkspaceError, summarize_decisions

Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Items per page")]
Cursor = Annotated[str | None, Query(description="`next_cursor` from the previous page")]
ERRORS: dict[int | str, dict[str, Any]] = {
    status: {"model": ErrorEnvelope} for status in (400, 403, 404, 409, 422)
}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _error(status: int, code: str, message: str) -> JSONResponse:
    body = ErrorEnvelope.model_validate({"error": {"code": code, "message": message}})
    return JSONResponse(status_code=status, content=body.model_dump(mode="json"))


def summarize(report: ReconReport, decisions: Sequence[Decision]) -> ReconSummary:
    sources = [
        SourceSummary(
            name=s.name, kind=s.kind, matches=s.counts.matches,
            needs_review=s.counts.by_status.get(MatchStatus.REVIEW.value, 0),
            bank_covered=s.counts.bank_covered, bank_matched=s.counts.bank_matched,
            unmatched_bank=s.counts.bank_unmatched, records=s.counts.records,
            records_matched=s.counts.records_matched, unmatched_records=s.counts.records_unmatched,
            by_tier=s.counts.by_tier, by_status=s.counts.by_status, totals=s.totals,
        )
        for s in report.sources
    ]  # fmt: skip
    return ReconSummary(period=report.period, timezone=report.timezone, balanced=report.balanced,
                        report_digest=report.digest, bank=report.bank, sources=sources,
                        decisions=summarize_decisions(list(decisions)))  # fmt: skip


def create_app(  # noqa: PLR0915 - the routes are closures over one reader
    root: Path,
    *,
    provider: LLMProvider | None = None,
    read_only: bool = False,
    cors_origins: Sequence[str] = (),
    dashboard: Path | None = None,
) -> FastAPI:
    reader = WorkspaceReader(root)
    write_lock = threading.Lock()
    app = FastAPI(
        title="Tally API",
        version=__version__,
        description="Reconciliation and spend intelligence on the public Rho API. "
        "Money is in integer minor units (cents).",
        openapi_url="/v1/openapi.json",
        docs_url="/docs",
        redoc_url=None,
    )
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(cors_origins),
            allow_methods=["GET", "POST"],
            allow_headers=["content-type"],
        )

    @app.exception_handler(ApiError)
    async def api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return _error(exc.status, exc.code, exc.message)

    @app.exception_handler(WorkspaceError)
    async def workspace_error(_request: Request, exc: WorkspaceError) -> JSONResponse:
        return _error(404, "workspace_not_ready", str(exc))

    @app.exception_handler(SnapshotError)
    async def snapshot_error(_request: Request, exc: SnapshotError) -> JSONResponse:
        return _error(404, "snapshot_missing", str(exc))

    @app.exception_handler(CursorError)
    async def cursor_error(_request: Request, exc: CursorError) -> JSONResponse:
        if exc.stale:
            return _error(409, "stale_cursor", str(exc))
        return _error(400, "invalid_cursor", str(exc))

    @app.exception_handler(ToolError)
    async def tool_error(_request: Request, exc: ToolError) -> JSONResponse:
        return _error(422, "invalid_filter", str(exc))

    def llm() -> LLMProvider:
        return provider or make_provider()

    def report() -> ReconReport:
        found = reader.report()
        if found is None:
            raise ApiError(
                404, "no_report", "no reconciliation has been run; run `tally reconcile`"
            )
        return found

    def page[T](items: Sequence[T], cursor: str | None, limit: int, version: str,
                filters: Mapping[str, Any]) -> Page[T]:  # fmt: skip
        data, nxt = paginate(items, cursor=cursor, limit=limit, version=version, filters=filters)
        return Page[T](data=data, next_cursor=nxt, total=len(items))

    v1 = APIRouter(prefix="/v1", responses=ERRORS)

    @v1.get("/health")
    def health() -> Envelope[Health]:
        exists = reader.ws.exists()
        has_report = exists and (reader.ws.reports_dir / "latest.json").exists()
        source, profile = "none", "business"
        if exists:
            profile = reader.settings().profile
            if reader.ws.resolve(reader.ws.config().snapshot).exists():
                source = data_kind(reader.data().snapshot)
        return Envelope[Health](data=Health(version=__version__, workspace=exists,
                                            report=has_report, read_only=read_only,
                                            ai_provider=llm().name, data_source=source,
                                            profile=profile))  # fmt: skip

    @v1.get("/reconciliation")
    def reconciliation() -> Envelope[ReconSummary]:
        """Headline numbers of the latest reconciliation, per source, with balancing totals."""
        return Envelope[ReconSummary](data=summarize(report(), reader.ws.decisions.load()))

    @v1.get("/reconciliation/matches")
    def matches(
        source: str | None = None,
        status: MatchStatus | None = None,
        tier: str | None = None,
        cursor: Cursor = None,
        limit: Limit = DEFAULT_LIMIT,
    ) -> Page[Match]:
        r = report()
        items = [m for s in r.sources for m in s.matches
                 if source in (None, s.name) and status in (None, m.status)
                 and tier in (None, m.tier.value)]  # fmt: skip
        filters = {"source": source, "status": status, "tier": tier}
        return page(items, cursor, limit, r.digest, filters)

    @v1.get("/reconciliation/unmatched-bank")
    def unmatched_bank(source: str | None = None, cursor: Cursor = None,
                       limit: Limit = DEFAULT_LIMIT) -> Page[UnmatchedBank]:  # fmt: skip
        r = report()
        items = [u for s in r.sources if source in (None, s.name) for u in s.unmatched_bank]
        return page(items, cursor, limit, r.digest, {"source": source})

    @v1.get("/reconciliation/unmatched-records")
    def unmatched_records(source: str | None = None, cursor: Cursor = None,
                          limit: Limit = DEFAULT_LIMIT) -> Page[UnmatchedRecord]:  # fmt: skip
        r = report()
        items = [u for s in r.sources if source in (None, s.name) for u in s.unmatched_records]
        return page(items, cursor, limit, r.digest, {"source": source})

    @v1.get("/review")
    def review(source: str | None = None, cursor: Cursor = None,
               limit: Limit = DEFAULT_LIMIT) -> Page[Match]:  # fmt: skip
        """Matches waiting for a decision, from the latest report."""
        r = report()
        items = [m for s in r.sources for m in s.matches
                 if m.status is MatchStatus.REVIEW and source in (None, s.name)]  # fmt: skip
        return page(items, cursor, limit, r.digest, {"source": source})

    def decide(match_id: str, verdict: Verdict, body: DecisionRequest) -> Envelope[DecisionResult]:
        if read_only:
            raise ApiError(403, "read_only", "this server is read-only; decisions are disabled")
        with write_lock:
            try:
                decision = reader.ws.decide(match_id, verdict, body.note)
            except StaleReportError as exc:
                raise ApiError(409, "stale_report", str(exc)) from None
            except WorkspaceError as exc:
                raise ApiError(404, "match_not_found", str(exc)) from None
            except DecisionError as exc:
                raise ApiError(422, "invalid_decision", str(exc)) from None
            fresh = reader.ws.run()
        summary = summarize(fresh, reader.ws.decisions.load())
        return Envelope[DecisionResult](data=DecisionResult(decision=decision, summary=summary))

    @v1.post("/review/{match_id}/accept")
    def accept(match_id: str, body: DecisionRequest | None = None) -> Envelope[DecisionResult]:
        """Accept a match; the reconciliation re-runs and keeps it from now on."""
        return decide(match_id, Verdict.ACCEPT, body or DecisionRequest())

    @v1.post("/review/{match_id}/reject")
    def reject(match_id: str, body: DecisionRequest | None = None) -> Envelope[DecisionResult]:
        """Reject a match; the reconciliation re-runs and never proposes that pairing again."""
        return decide(match_id, Verdict.REJECT, body or DecisionRequest())

    @v1.get("/decisions")
    def decisions(cursor: Cursor = None, limit: Limit = DEFAULT_LIMIT) -> Page[Decision]:
        """Effective decisions (the latest per match), by match id."""
        effective = list(latest(reader.ws.decisions.load()).values())
        version = str(len(reader.ws.audit.lines()))
        return page(effective, cursor, limit, version, {})

    @v1.get("/alerts")
    def alerts(
        type: str | None = None,
        severity: str | None = None,
        cursor: Cursor = None,
        limit: Limit = DEFAULT_LIMIT,
    ) -> Page[Alert]:
        """Unusual spend over the last 90 days, most severe and most recent first."""
        data = reader.data()
        found = [a for a in detect_alerts(data.bank, as_of=data.as_of, tz=data.tz)
                 if type in (None, a.type) and severity in (None, a.severity.value)]  # fmt: skip
        filters = {"type": type, "severity": severity}
        return page(found, cursor, limit, reader.snapshot_sha256(), filters)

    @v1.get("/transactions")
    def transactions(
        *,
        start: str | None = None,
        end: str | None = None,
        vendor: str | None = None,
        category: str | None = None,
        direction: str = "any",
        status: str = "settled",
        cursor: Cursor = None,
        limit: Limit = DEFAULT_LIMIT,
    ) -> Page[TransactionOut]:
        """Bank transactions, newest first. Dates are business-time-zone dates."""
        data = reader.data()
        filters = {"start": start, "end": end, "vendor": vendor, "category": category,
                   "direction": direction, "status": status}  # fmt: skip
        chosen = select(data, parse_filters(data, filters))
        chosen.sort(key=lambda t: (t.date, t.id), reverse=True)
        rows = [TransactionOut(id=t.id, date=t.date.isoformat(), counterparty=t.counterparty,
                               amount_cents=t.amount.amount, type=t.transaction_type,
                               status=t.status, category=data.categories[t.id].category)
                for t in chosen]  # fmt: skip
        return page(rows, cursor, limit, reader.snapshot_sha256(), filters)

    @v1.get("/today")
    def today(
        since: Annotated[
            dt.datetime | None,
            Query(description="`watermark` from the previous visit; omit on a first visit"),
        ] = None,
    ) -> Envelope[TodayFacts]:
        """Cash, this week, what needs a decision and what is new since the last visit."""
        return Envelope[TodayFacts](data=compute_today(reader.data(), since))

    @v1.get("/subscriptions")
    def subscriptions() -> Envelope[SubscriptionsFacts]:
        """Recurring monthly charges: cost per month and year, next charge, price changes."""
        return Envelope[SubscriptionsFacts](data=compute_subscriptions(reader.data()))

    def budgets_for(month: str | None) -> BudgetsFacts:
        data = reader.data()
        currency = main_currency(data)
        try:
            limits = load_budgets(reader.ws.dir / BUDGETS_FILE, currency, data.spend_categories)
            return compute_budgets(data, limits, currency, month)
        except BudgetError as exc:
            raise ApiError(422, "invalid_budget", str(exc)) from None

    @v1.get("/budgets")
    def budgets(
        month: Annotated[
            str | None,
            Query(pattern=r"^\d{4}-\d{2}$", description="YYYY-MM; the latest month by default"),
        ] = None,
    ) -> Envelope[BudgetsFacts]:
        """Spend by category this month against the monthly limits in budgets.yaml."""
        return Envelope[BudgetsFacts](data=budgets_for(month))

    @v1.post("/budgets")
    def update_budget(body: BudgetRequest) -> Envelope[BudgetsFacts]:
        """Set or remove one category's monthly limit (in the workspace, never in Rho)."""
        if read_only:
            raise ApiError(403, "read_only", "this server is read-only; budgets cannot be changed")
        data = reader.data()
        currency = main_currency(data)
        with write_lock:
            try:
                set_budget(reader.ws, body.category, body.monthly_cents, currency,
                           data.spend_categories)  # fmt: skip
            except BudgetError as exc:
                raise ApiError(422, "invalid_budget", str(exc)) from None
        return Envelope[BudgetsFacts](data=budgets_for(None))

    # -- settings -----------------------------------------------------------------------

    def writable(what: str) -> None:
        if read_only:
            raise ApiError(403, "read_only", f"this server is read-only; {what} cannot be changed")

    def current_settings() -> Envelope[SettingsOut]:
        view = settings_view(reader.ws, reader.data(), reader.settings(), read_only=read_only)
        return Envelope[SettingsOut](data=view)

    def change_settings(
        change: str, update: Callable[[Settings], Settings]
    ) -> Envelope[SettingsOut]:
        writable("settings")
        with write_lock:
            try:
                save_settings(reader.ws, update(reader.settings()), change=change)
            except SettingsError as exc:
                raise ApiError(422, "invalid_settings", str(exc)) from None
            except ValidationError as exc:
                problems = "; ".join(e["msg"].removeprefix("Value error, ") for e in exc.errors())
                raise ApiError(422, "invalid_settings", problems) from None
        return current_settings()

    @v1.get("/settings")
    def settings() -> Envelope[SettingsOut]:
        """Profile, categories, vendor rules and nicknames, and where the data comes from."""
        return current_settings()

    @v1.post("/settings/profile")
    def set_profile(body: ProfileRequest) -> Envelope[SettingsOut]:
        """Use the business or the personal set of built-in categories and vendor rules."""
        profile = body.profile
        return change_settings(f"profile {profile}",
                               lambda s: s.model_copy(update={"profile": profile}))  # fmt: skip

    @v1.post("/settings/categories")
    def set_category(body: CategoryRequest) -> Envelope[SettingsOut]:
        """Add or remove a spending category of your own."""
        name = " ".join(body.name.split())

        def update(s: Settings) -> Settings:
            own = [c for c in s.categories if c.lower() != name.lower()]
            if body.action == "add":
                if name.lower() in {c.lower() for c in s.spend_categories}:
                    raise SettingsError(f"{name!r} is already a category")
                own.append(name)
            elif len(own) == len(s.categories):
                raise SettingsError(f"{name!r} is not one of your own categories")
            return Settings.model_validate({**s.model_dump(), "categories": own})

        return change_settings(f"category {body.action} {name}", update)

    @v1.post("/settings/nicknames")
    def set_nickname(body: NicknameRequest) -> Envelope[SettingsOut]:
        """Show a vendor under a name of your choosing (null goes back to the bank's)."""
        bank = " ".join(body.bank_name.split())

        def update(s: Settings) -> Settings:
            names = {k: v for k, v in s.nicknames.items() if k.lower() != bank.lower()}
            if body.nickname and " ".join(body.nickname.split()) != bank:
                names[bank] = body.nickname
            return Settings.model_validate({**s.model_dump(), "nicknames": names})

        return change_settings(f"nickname {bank}", update)

    @v1.post("/settings/pinned")
    def set_pinned(body: PinRequest) -> Envelope[SettingsOut]:
        """Pin an Ask question to Today, or unpin it. Only answerable questions can be pinned."""
        question = clean(body.question)
        if body.action == "pin":
            return change_settings(f"pin {question}",
                                   lambda s: with_pin(s, reader.data(), question))  # fmt: skip
        return change_settings(f"unpin {question}", lambda s: without_pin(s, question))

    @v1.get("/pinned")
    def pinned() -> Envelope[PinnedFacts]:
        """Answers to the pinned questions, from the offline answerer (no model involved)."""
        return Envelope[PinnedFacts](data=answer_pinned(reader.data(), reader.settings().pinned))

    @v1.post("/settings/rules")
    def set_rule(body: RuleRequest) -> Envelope[SettingsOut]:
        """File every vendor whose name contains a keyword under a category (null removes)."""
        writable("rules")
        with write_lock:
            s = reader.settings()
            try:
                own = load_own_rules(reader.ws, s)
                if body.category is None:
                    rules = remove_rule(own, body.keyword)
                else:
                    if body.category not in s.spend_categories:
                        raise SettingsError(f"{body.category!r} is not a spending category")
                    rules = add_rule(own, body.category, body.keyword)
                save_rules(reader.ws, rules, s, change=f"rule {body.keyword} -> {body.category}")
            except SettingsError as exc:
                raise ApiError(422, "invalid_rule", str(exc)) from None
        return current_settings()

    @v1.post("/import")
    def import_file(body: ImportRequest) -> Envelope[ImportOut]:
        """Add a bank statement export (CSV) to this workspace's data."""
        writable("data")
        with write_lock:
            try:
                r = import_statement(reader.ws, body.text, account_name=body.account_name,
                                     account_type=body.account_type)  # fmt: skip
            except StatementError as exc:
                raise ApiError(422, "invalid_statement", str(exc)) from None
        out = ImportOut(
            layout=r.layout,
            account_name=r.account_name,
            account_type=r.account_type,
            rows=r.rows,
            added=r.added,
            unchanged=r.unchanged,
            first_date=str(r.first_date) if r.first_date else None,
            last_date=str(r.last_date) if r.last_date else None,
            skipped=r.skipped,
        )
        return Envelope[ImportOut](data=out)

    @v1.get("/brief")
    def brief() -> Envelope[BriefOut]:
        """The weekly founder brief. Figures are computed; only the summary is phrased."""
        data = reader.data()
        facts = compute_brief(data.snapshot, tz=data.tz, report=data.report)
        result = render_brief(facts, llm())
        return Envelope[BriefOut](data=BriefOut(facts=facts, summary=result.summary.text,
                                                summary_meta=result.summary.meta(),
                                                markdown=result.markdown))  # fmt: skip

    @v1.post("/ask")
    def ask(body: AskRequest) -> Envelope[AnswerOut]:
        """Answer a question from the bank data with cited IDs, or refuse."""
        answer = ask_question(reader.data(), body.question, llm())
        return Envelope[AnswerOut](data=AnswerOut.model_validate(answer.to_dict()))

    @v1.get("/audit/verify")
    def audit_verify() -> Envelope[VerifyOut]:
        """Check the audit chain and replay the last reconciliation."""
        result = reader.ws.verify()
        return Envelope[VerifyOut](data=VerifyOut(ok=result.ok, checks=result.lines))

    app.include_router(v1)
    if dashboard is not None:
        # The static dashboard (`pnpm build:local`) on the same origin, after the API
        # routes so /v1 and /docs keep their meaning.
        app.mount("/", StaticFiles(directory=dashboard, html=True), name="dashboard")
    default_openapi = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            app.openapi_schema = stabilize_openapi(default_openapi())
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]  # FastAPI's documented override hook
    return app


# FastAPI takes response descriptions from http.HTTPStatus, whose phrase for 422 changed
# in Python 3.13 ("Unprocessable Entity" became "Unprocessable Content"). Pinning it keeps
# the exported schema, and the dashboard types generated from it, the same on every
# supported Python version.
UNPROCESSABLE = "Unprocessable Content"


def stabilize_openapi(schema: dict[str, Any]) -> dict[str, Any]:
    for operations in schema.get("paths", {}).values():
        for operation in operations.values():
            response = operation.get("responses", {}).get("422")
            if response is not None:
                response["description"] = UNPROCESSABLE
    return schema


def _flag(env: Mapping[str, str], name: str) -> bool:
    return env.get(name, "").strip().lower() in ("1", "true", "yes")


def app_from_env(env: Mapping[str, str] | None = None) -> FastAPI:
    """Build the app from TALLY_DIR, TALLY_READ_ONLY, TALLY_CORS_ORIGINS, TALLY_DEMO and
    TALLY_AI (the provider is chosen once, at startup).

    With TALLY_DEMO set and no workspace at TALLY_DIR (default: a new temporary
    directory), a demo workspace is created and reconciled first.
    """
    env = os.environ if env is None else env
    demo = _flag(env, "TALLY_DEMO")
    if env.get("TALLY_DIR"):
        root = Path(env["TALLY_DIR"])
    elif demo:
        root = Path(tempfile.mkdtemp(prefix="tally-demo-"))
    else:
        root = Path()
    if demo and not WorkspaceReader(root).ws.exists():
        create_demo(root).run()
    origins = [o.strip() for o in env.get("TALLY_CORS_ORIGINS", "").split(",") if o.strip()]
    return create_app(
        root,
        provider=make_provider(env=env),
        read_only=_flag(env, "TALLY_READ_ONLY"),
        cors_origins=origins,
    )
