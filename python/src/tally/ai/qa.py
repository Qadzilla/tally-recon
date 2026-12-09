"""Ask-your-bank: answers with citations, or a refusal when the data cannot support one.

Two paths share the tools in :mod:`tally.ai.tools`:

- **Model path** (``ClaudeProvider``): a tool-use loop. The final answer is validated
  against everything the tools returned; it must cite at least one ID unless it refuses.
  One correction round is allowed; after that, or on any provider error, the offline
  answer is used and the reason recorded.
- **Offline path**: a deterministic parser recognises a fixed set of question shapes
  (totals, counts, averages, largest, last payment, top vendors, monthly breakdown,
  money in, balances, burn, runway, pending, reconciliation, alerts), calls the same
  tools and fills a sentence template. Anything else is refused.

Questions about the future, requests for advice or credentials, metrics the bank data
does not contain (margin, profit, churn) and periods outside the data are refused on
both paths.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from tally.ai.periods import Period, parse_period
from tally.ai.phrase import unsupported
from tally.ai.prompt import load_prompt
from tally.ai.provider import LLMProvider, LLMRequest, ProviderError
from tally.ai.tools import QAData, ToolError, run_tool, tool_specs
from tally.ai.validators import FactIndex, cited_ids, validate_text
from tally.models.money import format_minor_units
from tally.rho.redact import redacting_logger

log = redacting_logger("tally.ai")
REFUSAL = "I can't answer that from the data"
MAX_TOOL_TURNS = 8
MAX_CITED = 5
TOP_DEFAULT = 5
ACRONYM_MIN_WORDS = 3  # "Amazon Web Services" can be asked about as "AWS"
CURLY_APOSTROPHE = "\N{RIGHT SINGLE QUOTATION MARK}"
Source = Literal["llm", "llm_retry", "offline"]

_SECRET = re.compile(
    r"\b(password|passcode|login|log in|credentials?|pin|ssn|social security|"
    r"account number|routing number|api key|token)\b"
)
_ADVICE = re.compile(r"\b(should|recommend|advice|advise|good idea|worth it|ought to)\b")
_FUTURE = re.compile(
    r"\b(will|forecast|predict|projected|projection|going to|next (week|month|quarter|year))\b"
)
_UNSUPPORTED = re.compile(
    r"\b(margin|profit|profitability|ebitda|churn|cac|ltv|arr|mrr|valuation|headcount|"
    r"employees|customers? count)\b"
)
_CATEGORY_WORDS: dict[str, tuple[str, ...]] = {
    "Travel": ("travel", "trips", "flights", "hotels"),
    "Software": ("software", "saas"),
    "Meals and entertainment": ("meals", "entertainment", "dining", "restaurants", "food"),
    "Advertising": ("advertising", "ads", "marketing"),
    "Payroll and benefits": ("payroll", "salaries", "wages", "benefits"),
    "Cloud and hosting": ("cloud", "hosting", "infrastructure"),
    "AI and APIs": ("ai", "apis", "llm", "llms"),
    "Rent and office": ("rent", "office space"),
    "Professional services": ("legal", "lawyers", "accounting", "professional services"),
    "Insurance": ("insurance",),
    "Office and supplies": ("supplies", "office supplies"),
    "Bank fees": ("bank fees", "fees"),
    # The personal profile. Only categories the workspace has are considered, so the
    # overlap with the business words above ("dining", "rent") never competes.
    "Groceries": ("groceries", "grocery", "supermarket", "supermarkets"),
    "Dining": ("dining", "restaurants", "eating out", "takeout", "food"),
    "Transport": ("transport", "transportation", "gas", "fuel", "rideshare", "taxis", "parking"),
    "Shopping": ("shopping",),
    "Housing": ("housing", "rent", "mortgage"),
    "Utilities": ("utilities", "electricity", "electric bill", "internet", "phone bill"),
    "Health": ("health", "medical", "pharmacy", "doctors"),
    "Entertainment": ("entertainment", "streaming", "movies", "concerts"),
    "Personal care": ("personal care", "haircuts", "salon"),
    "Education": ("education", "tuition", "courses"),
    "Gifts and donations": ("gifts", "donations", "charity"),
}
_TYPE_WORDS = (
    (re.compile(r"\binternational wires?\b"), "international_wire_out"),
    (re.compile(r"\bwires?\b"), "wire_out"),
    (re.compile(r"\bchecks?\b(?! (our|the|my))"), "check_payment"),
    (re.compile(r"\bach\b"), "ach_debit"),
    (re.compile(r"\bcards?\b"), "card_debit"),
)
_NAME_AFTER = re.compile(
    r"\b(?:on|with|to|at|from|for|by|pay|paid)\s+((?:[A-Z][\w&.'-]*)(?:\s+[A-Z][\w&.'-]*)*)"
)
_NOT_NAMES = {
    "I",
    "We",
    "Our",
    "Q1",
    "Q2",
    "Q3",
    "Q4",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Sept",
    "Oct",
    "Nov",
    "Dec",
}


@dataclass(frozen=True)
class ToolUse:
    name: str
    input: dict[str, Any]
    result: dict[str, Any]


@dataclass(frozen=True)
class Answer:
    question: str
    text: str
    refused: bool
    citations: list[str]
    source: Source
    provider: str
    model: str | None
    prompt: str
    tools: list[ToolUse] = field(default_factory=list)
    fallback_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "answer": self.text,
            "refused": self.refused,
            "citations": self.citations,
            "source": self.source,
            "provider": self.provider,
            "model": self.model,
            "prompt": self.prompt,
            "tool_calls": [{"name": t.name, "input": t.input} for t in self.tools],
            "fallback_reason": self.fallback_reason,
        }


def is_refusal(text: str) -> bool:
    return text.strip().replace(CURLY_APOSTROPHE, "'").lower().startswith(REFUSAL.lower())


def refuse(reason: str) -> str:
    return f"{REFUSAL}: {reason}."


def money(cents: int) -> str:
    return format_minor_units(abs(cents), "USD")


def cite(ids: list[str]) -> str:
    return " [" + ", ".join(ids[:MAX_CITED]) + "]" if ids else ""


# -- offline answerer -----------------------------------------------------------------


@dataclass
class _Ask:
    data: QAData
    question: str
    q: str
    period: Period
    vendor: str | None
    category: str | None
    ttype: str | None
    uses: list[ToolUse] = field(default_factory=list)

    def call(self, name: str, **args: Any) -> dict[str, Any]:
        result = run_tool(self.data, name, args)
        self.uses.append(ToolUse(name, args, result))
        return result

    def filters(self, direction: str = "out") -> dict[str, Any]:
        start, end = self.period.iso()
        args: dict[str, Any] = {"start": start, "end": end, "direction": direction}
        if self.vendor:
            args["vendor"] = self.vendor
        if self.category:
            args["category"] = self.category
        if self.ttype:
            args["transaction_type"] = self.ttype
        return args

    @property
    def span(self) -> str:
        start, end = self.period.iso()
        return f"from {start} to {end}"

    @property
    def subject(self) -> str:
        if self.vendor:
            matches = self.data.match_vendors(self.vendor)
            others = [m for m in matches if m != self.vendor]
            return f"{self.vendor} (including {', '.join(others)})" if others else self.vendor
        if self.category:
            return f"{self.category.lower()}"
        if self.ttype:
            return self.ttype.replace("_", " ") + " payments"
        return "all spending"


def _find_vendor(data: QAData, question: str) -> tuple[str | None, str | None]:
    """A known vendor named in the question, or an unknown name the question asks about."""
    q = question.lower()
    best: str | None = None
    for vendor in data.vendors:
        names = {vendor.lower()}
        words = re.findall(r"[a-z0-9]+", vendor.lower())
        if len(words) >= ACRONYM_MIN_WORDS:
            names.add("".join(w[0] for w in words))
        for name in names:
            if re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", q) and (
                best is None or len(vendor) > len(best)
            ):
                best = vendor
    category_words = {w for ws in _CATEGORY_WORDS.values() for w in ws}
    category_words |= {c.lower() for c in data.category_names}
    named = [
        " ".join(w for w in m.group(1).split() if w not in _NOT_NAMES)
        for m in _NAME_AFTER.finditer(question)
    ]
    named = [n for n in named if n and n.lower() not in category_words]
    if best:
        # "Stripe Atlas" is not "Stripe": a named phrase that extends the vendor's name
        # with more words is a different vendor.
        longer = [n for n in named if n.lower().startswith(best.lower() + " ")]
        return (None, longer[0]) if longer else (best, None)
    return (None, named[0]) if named else (None, None)


def _find_category(data: QAData, q: str) -> str | None:
    """The workspace category a question names: by its own name first, then by a synonym."""
    for category in sorted(data.spend_categories, key=len, reverse=True):
        if re.search(rf"\b{re.escape(category.lower())}\b", q):
            return category
    known = data.category_names
    for category, words in _CATEGORY_WORDS.items():
        if category in known and any(re.search(rf"\b{re.escape(w)}\b", q) for w in words):
            return category
    return None


def _find_type(q: str) -> str | None:
    for pattern, ttype in _TYPE_WORDS:
        if pattern.search(q):
            return ttype
    return None


def _top_n(q: str) -> int:
    m = re.search(r"\btop\s+(\d{1,2})\b", q)
    return int(m.group(1)) if m else TOP_DEFAULT


def _ids(rows: list[dict[str, Any]], key: str = "id") -> list[str]:
    return [str(r[key]) for r in rows]


def _spend(a: _Ask) -> str:
    r = a.call("aggregate", **a.filters())
    if r["count"] == 0:
        return f"There were no settled payments for {a.subject} {a.span}."
    ids = [i for g in r["groups"] for i in g["transaction_ids"]]
    return (
        f"You spent {money(r['total_cents'])} on {a.subject} {a.span}, across "
        f"{r['count']} transactions.{cite(ids)}"
    )


def _count(a: _Ask) -> str:
    r = a.call("aggregate", **a.filters())
    ids = [i for g in r["groups"] for i in g["transaction_ids"]]
    return (
        f"There were {r['count']} settled payments for {a.subject} {a.span}, totalling "
        f"{money(r['total_cents'])}.{cite(ids)}"
    )


def _average(a: _Ask) -> str:
    r = a.call("aggregate", **a.filters())
    if r["count"] == 0:
        return f"There were no settled payments for {a.subject} {a.span}."
    g = r["groups"][0]
    return (
        f"The average payment for {a.subject} {a.span} was {money(g['average_cents'])}, "
        f"across {g['count']} payments.{cite(g['transaction_ids'])}"
    )


def _largest(a: _Ask) -> str:
    r = a.call("search_transactions", **a.filters(), order="largest")
    if not r["transactions"]:
        return f"There were no settled payments for {a.subject} {a.span}."
    t = r["transactions"][0]
    return (
        f"The largest payment {a.span} was {money(t['amount_cents'])} to "
        f"{t['counterparty']} on {t['date']}.{cite([t['id']])}"
    )


def _last_payment(a: _Ask) -> str:
    r = a.call("search_transactions", **a.filters(), order="newest")
    if not r["transactions"]:
        return f"There were no settled payments for {a.subject} {a.span}."
    t = r["transactions"][0]
    return (
        f"The most recent payment to {t['counterparty']} was {money(t['amount_cents'])} on "
        f"{t['date']}.{cite([t['id']])}"
    )


def _top_vendors(a: _Ask) -> str:
    n = _top_n(a.q)
    r = a.call("aggregate", **a.filters(), group_by="vendor")
    groups = r["groups"][:n]
    if not groups:
        return f"There were no settled payments {a.span}."
    parts = [f"{g['key']} ({money(g['total_cents'])})" for g in groups]
    ids = [g["transaction_ids"][0] for g in groups]
    return f"The top {len(groups)} vendors by spend {a.span} were {'; '.join(parts)}.{cite(ids)}"


def _by_month(a: _Ask) -> str:
    r = a.call("aggregate", **a.filters(), group_by="month")
    if not r["groups"]:
        return f"There were no settled payments for {a.subject} {a.span}."
    parts = [f"{g['key']}: {money(g['total_cents'])}" for g in r["groups"]]
    ids = [g["transaction_ids"][0] for g in r["groups"]]
    return f"Spend on {a.subject} by month: {'; '.join(parts)}.{cite(ids)}"


def _money_in(a: _Ask) -> str:
    r = a.call("aggregate", **a.filters("in"))
    ids = [i for g in r["groups"] for i in g["transaction_ids"]]
    note = (
        (" Tally cannot tell revenue apart from other deposits, so this is all money received.")
        if re.search(r"\b(revenue|income|sales)\b", a.q)
        else ""
    )
    return (
        f"Money received {a.span} was {money(r['total_cents'])} across {r['count']} "
        f"transactions.{note}{cite(ids)}"
    )


def _balances(a: _Ask) -> str:
    r = a.call("balances")
    if "runway" in a.q:
        if r["runway_months_tenths"] is None:
            return "Runway is not limited by burn: operating cash flow was positive."
        tenths = r["runway_months_tenths"]
        return (
            f"Runway is {tenths // 10}.{tenths % 10} months: cash of "
            f"{money(r['cash_total_cents'])} divided by average net burn of "
            f"{money(r['net_burn_cents'])} a month over {r['burn_months'][0]} to "
            f"{r['burn_months'][-1]}."
        )
    if "burn" in a.q:
        return (
            f"Net burn averaged {money(r['net_burn_cents'])} a month over "
            f"{r['burn_months'][0]} to {r['burn_months'][-1]}; gross outflows averaged "
            f"{money(r['gross_burn_cents'])} a month."
        )
    if "pending" in a.q:
        p = a.call("search_transactions", status="pending")
        return (
            f"{r['pending_count']} transactions are pending, totalling "
            f"{money(r['pending_cents'])}.{cite(_ids(p['transactions']))}"
        )
    return (
        f"Cash on hand is {money(r['cash_total_cents'])} across "
        f"{len(r['cash_accounts'])} checking and savings accounts, as of "
        f"{r['balances_as_of'][:10]}."
    )


def _reconciliation(a: _Ask) -> str:
    r = a.call("reconciliation_status")
    if not r["available"]:
        return refuse("no reconciliation has been run yet (run `tally reconcile`)")
    span = f"The latest reconciliation ({r['period_start']} to {r['period_end']})"
    if re.search(r"\breview\b", a.q):
        return f"{span} has {r['needs_review_count']} matches waiting for review."
    if re.search(r"\b(unmatched|missing|not matched)\b", a.q):
        if re.search(r"\b(book|books|ledger|records?|bills?|receipts?)\b", a.q):
            return f"{span} has {r['unmatched_records_count']} unmatched book records."
        return f"{span} has {r['unmatched_bank_count']} unmatched bank transactions."
    return (
        f"{span}: {r['bank_reconciled']} bank transactions fully reconciled, "
        f"{r['bank_partial']} partly reconciled and {r['bank_unreconciled']} not "
        f"reconciled; {r['needs_review_count']} matches are waiting for review."
    )


_ALERT_TYPES = (
    (re.compile(r"\bduplicat"), "duplicate_charge"),
    (re.compile(r"\b(price|prices|pricing)\b"), "subscription_price_change"),
    (re.compile(r"\b(new vendors?|never (used|paid|seen)|first time)\b"), "new_vendor"),
    (re.compile(r"\b(spikes?|jumps?)\b"), "amount_spike"),
    (re.compile(r"\bround\b"), "round_number"),
    (re.compile(r"\b(night|weekend|timing)\b"), "unusual_timing"),
)


def _alerts(a: _Ask) -> str:
    kind = next((k for pattern, k in _ALERT_TYPES if pattern.search(a.q)), None)
    args: dict[str, Any] = {"type": kind} if kind else {}
    if a.period.explicit:
        args["start"], args["end"] = a.period.iso()
    r = a.call("list_alerts", **args)
    label = kind.replace("_", " ") + " alerts" if kind else "alerts"
    if r["count"] == 0:
        return f"Tally found no {label} {a.span if a.period.explicit else 'in the data'}."
    lines = [f"Tally found {r['count']} {label}. The most important:"]
    for alert in r["alerts"][:MAX_CITED]:
        lines.append(f"- {alert['title']}{cite(alert['transaction_ids'])}")
    return "\n".join(lines)


_RECON_Q = re.compile(r"\b(reconcil\w*|unmatched|need(s)? review|matched)\b")
_ALERT_Q = re.compile(
    r"\b(duplicat\w*|price|alerts?|anomal\w*|unusual|suspicious|spikes?|new vendors?|"
    r"never (used|paid|seen)|round)\b"
)
_BALANCE_Q = re.compile(r"\b(runway|burn|cash|balances?|in the bank|pending)\b")
_MONEY_IN_Q = re.compile(
    r"\b(came in|received|deposits?|inflows?|incoming|revenue|income|sales|money in)\b"
)
_LARGEST_Q = re.compile(r"\b(largest|biggest|most expensive|highest)\b")
_TOP_Q = re.compile(r"\btop\s+(\d+\s+)?vendors?\b|\bwho did we (pay|spend) the most\b")
_LAST_Q = re.compile(r"\b(when did we last|last (paid|pay|payment|charge)|most recent|latest)\b")
_AVERAGE_Q = re.compile(r"\b(average|avg|typical|mean)\b")
_MONTHLY_Q = re.compile(r"\b(per month|by month|each month|monthly|month by month)\b")
_COUNT_Q = re.compile(r"\bhow many\b")
_SPEND_Q = re.compile(r"\b(how much|total|spen[dt]|cost|paid|pay|charges?|sent|send)\b")

# First match wins, so more specific shapes come first.
_SHAPES: tuple[tuple[re.Pattern[str], Callable[[_Ask], str]], ...] = (
    (_RECON_Q, _reconciliation),
    (_ALERT_Q, _alerts),
    (_BALANCE_Q, _balances),
    (_MONEY_IN_Q, _money_in),
    (_LARGEST_Q, _largest),
    (_TOP_Q, _top_vendors),
    (_LAST_Q, _last_payment),
    (_AVERAGE_Q, _average),
    (_MONTHLY_Q, _by_month),
    (_COUNT_Q, _count),
    (_SPEND_Q, _spend),
)

_OUT_OF_SCOPE = (
    (_SECRET, "Tally only reads transaction data and never holds credentials"),
    (_ADVICE, "that asks for advice, and Tally only reports what the data shows"),
    (_FUTURE, "that asks about the future, and the data only covers the past"),
    (_UNSUPPORTED, "the bank data has no revenue, cost or customer breakdown for that"),
)


def _scope_problem(data: QAData, question: str, q: str) -> str | None:
    for pattern, reason in _OUT_OF_SCOPE:
        if pattern.search(q):
            return reason
    period = parse_period(question, as_of=data.as_of, first=data.first_date)
    if period.outside:
        return f"the question is about {period.label}, but {period.outside}"
    vendor, unknown = _find_vendor(data, question)
    if unknown:
        return f'there are no transactions with a vendor named "{unknown}"'
    missing = None if vendor or _find_category(data, q) else _other_category(data, q)
    if missing:
        names = ", ".join(data.spend_categories)
        return f"this workspace has no {missing} category; its categories are {names}"
    return None


def _other_category(data: QAData, q: str) -> str | None:
    """A category the question names that this workspace does not have (another profile's)."""
    known = data.category_names
    for category, words in _CATEGORY_WORDS.items():
        if category not in known and any(re.search(rf"\b{re.escape(w)}\b", q) for w in words):
            return category
    return None


def answer_offline(data: QAData, question: str) -> tuple[str, list[ToolUse], dict[str, Any]]:
    """Deterministic answer: text, the tool calls it made, and the query facts it used."""
    q = question.lower().strip()
    problem = _scope_problem(data, question, q)
    if problem:
        return refuse(problem), [], {}
    period = parse_period(question, as_of=data.as_of, first=data.first_date)
    vendor, _unknown = _find_vendor(data, question)
    ask = _Ask(
        data,
        question,
        q,
        period,
        vendor,
        None if vendor else _find_category(data, q),
        _find_type(q),
    )
    query = {"start": period.start.isoformat(), "end": period.end.isoformat(), "top_n": _top_n(q)}
    for pattern, handler in _SHAPES:
        if pattern.search(q):
            return handler(ask), ask.uses, query
    return refuse("Tally could not match the question to its bank data"), [], query


# -- model answerer -----------------------------------------------------------------


def _facts(uses: list[ToolUse], extra: dict[str, Any]) -> dict[str, Any]:
    return {"query": extra, "results": [u.result for u in uses]}


def _check(text: str, uses: list[ToolUse], extra: dict[str, Any]) -> list[str]:
    errors = validate_text(text, FactIndex.from_facts(_facts(uses, extra)))
    if not is_refusal(text) and not cited_ids(text):
        errors.append("the answer cites no transaction, alert or match IDs")
    return errors


def _run_tools(data: QAData, calls: Any) -> tuple[list[ToolUse], list[dict[str, Any]]]:
    uses: list[ToolUse] = []
    results: list[dict[str, Any]] = []
    for call in calls:
        try:
            out = run_tool(data, call.name, call.input)
            uses.append(ToolUse(call.name, dict(call.input), out))
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": call.id,
                    "content": json.dumps(out, sort_keys=True),
                }
            )
        except ToolError as exc:
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": call.id,
                    "content": f"Error: {exc}",
                    "is_error": True,
                }
            )
    return uses, results


def _model_answer(
    data: QAData, question: str, provider: LLMProvider
) -> tuple[str | None, Source, list[ToolUse], str | None]:
    prompt = load_prompt("qa")
    extra = {"data_start": data.first_date.isoformat(), "data_end": data.as_of.isoformat()}
    user = prompt.render(
        question=question, data_start=extra["data_start"], data_end=extra["data_end"]
    )
    messages: list[dict[str, Any]] = [{"role": "user", "content": user}]
    uses: list[ToolUse] = []
    corrected = False
    for _ in range(MAX_TOOL_TURNS):
        request = LLMRequest(
            task="qa",
            system=prompt.system,
            messages=list(messages),
            tools=tool_specs(data),
            max_tokens=4000,
        )
        try:
            response = provider.complete(request)
        except ProviderError as exc:
            return None, "llm", uses, f"provider error: {exc}"
        if response.tool_calls:
            new, results = _run_tools(data, response.tool_calls)
            uses += new
            messages.append({"role": "assistant", "content": response.raw_content or []})
            messages.append({"role": "user", "content": results})
            continue
        errors = _check(response.text, uses, extra)
        if not errors:
            return response.text, "llm_retry" if corrected else "llm", uses, None
        if corrected:
            log.warning("qa: model answer rejected twice: %s", errors)
            return None, "llm", uses, "validation failed after 2 attempts " + unsupported(errors)
        corrected = True
        messages.append({"role": "assistant", "content": response.raw_content or response.text})
        messages.append(
            {
                "role": "user",
                "content": (
                    "Your answer has problems:\n"
                    + "\n".join(f"- {e}" for e in errors)
                    + "\nUse only figures and IDs returned by the tools, cite the supporting IDs, "
                    "or refuse. Reply with the corrected answer only."
                ),
            }
        )
    return None, "llm", uses, f"no final answer after {MAX_TOOL_TURNS} turns"


def ask(data: QAData, question: str, provider: LLMProvider) -> Answer:
    """Answer ``question`` from ``data``. The model path falls back to the offline path."""
    prompt = load_prompt("qa")
    reason: str | None = None
    if not provider.offline:
        text, source, uses, reason = _model_answer(data, question, provider)
        if text is not None:
            return Answer(
                question,
                text,
                is_refusal(text),
                cited_ids(text),
                source,
                provider.name,
                provider.model,
                prompt.ref,
                uses,
            )
    text, uses, query = answer_offline(data, question)
    errors = (
        [] if is_refusal(text) else validate_text(text, FactIndex.from_facts(_facts(uses, query)))
    )
    if errors:  # a template bug: never show figures that did not validate
        reason = (
            (reason + "; " if reason else "")
            + "offline answer failed validation "
            + unsupported(errors)
        )
        text = refuse("Tally could not produce an answer it could verify")
    return Answer(
        question,
        text,
        is_refusal(text),
        cited_ids(text),
        "offline",
        provider.name,
        provider.model,
        prompt.ref,
        uses,
        reason,
    )
