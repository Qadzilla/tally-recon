"""Bank statement exports: parsing, vendor names, types, merging and the workspace guards.

Every statement here is made up and written inline; real exports never enter the repository.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tally.demo import create_demo
from tally.ingest.statement import (
    MAX_BYTES,
    SOURCE,
    ImportResult,
    StatementError,
    counterparty,
    import_statement,
    merge,
    read_statement,
    tracked_by_git,
    transaction_type,
)
from tally.settings import load_settings
from tally.workspace import Workspace

CHECKING = """Description,,Summary Amt.
Beginning balance as of 10/01/2026,,"1,000.00"
Total credits,,"2,500.00"
Total debits,,"-310.45"
Ending balance as of 10/31/2026,,"3,189.55"

Date,Description,Amount,Running Bal.
10/01/2026,Beginning balance as of 10/01/2026,,"1,000.00"
10/02/2026,"CHECKCARD 1001 TRADER JOE S #552 BROOKLYN NY 24431066275",-54.20,945.80
10/03/2026,"NORTHWIND LABS DES:PAYROLL ID:XXXX1 INDN:DOE J CO ID:XXXX5 PPD",2500.00,"3,445.80"
10/05/2026,"NETFLIX.COM 10/04 PURCHASE LOS GATOS CA",-15.49,"3,430.31"
10/06/2026,"UBER EATS PENDING SAN FRANCISCO CA",-31.76,"3,398.55"
10/09/2026,"Zelle payment to SAM RIVERA Conf# abc123",-40.00,"3,358.55"
10/15/2026,"CON ED OF NY DES:INTELL CK ID:XXXXX99 INDN:DOE J PPD",-169.00,"3,189.55"
"""

CARD = """Posted Date,Reference Number,Payee,Address,Amount
10/04/2026,24492150000000000001,"AMAZON.COM*AB12C AMZN.COM/BILL WA","AMZN.COM/BILL WA",-23.10
10/04/2026,24492150000000000002,"AMAZON.COM*AB12C AMZN.COM/BILL WA","AMZN.COM/BILL WA",-23.10
10/20/2026,24492150000000000003,"PAYMENT - THANK YOU","",400.00
10/22/2026,24492150000000000004,"SHELL OIL 57444 BROOKLYN NY","BROOKLYN NY",15.00
"""

GENERIC = """Transaction Date,Details,Debit,Credit
2026-10-02,Corner Bakery,4.50,
2026-10-03,Refund from Corner Bakery,,4.50
"""

NOW = dt.datetime(2026, 11, 1, 9, 0, tzinfo=dt.UTC)


def _import(
    root: Path, text: str = CHECKING, *, account_name: str = "BofA checking"
) -> ImportResult:
    return import_statement(Workspace(root), text, account_name=account_name, now=NOW)


# -- reading -------------------------------------------------------------------------


def test_reads_a_checking_export() -> None:
    st = read_statement(CHECKING)
    assert st.layout == "bofa_deposit"
    assert st.account_type == "checking"
    assert st.ending_balance_cents == 318955
    # The "Beginning balance" line has no amount and is not a transaction.
    assert len(st.rows) == 6
    assert sum(r.amount_cents for r in st.rows) == 318955 - 100000
    assert (st.first_date, st.last_date) == (dt.date(2026, 10, 2), dt.date(2026, 10, 15))


def test_reads_a_card_export() -> None:
    st = read_statement(CARD)
    assert st.layout == "bofa_card"
    assert st.account_type == "credit_card"
    assert st.ending_balance_cents is None
    assert [r.reference for r in st.rows][:2] == ["24492150000000000001", "24492150000000000002"]
    # The Address column's city comes off the end of the payee.
    assert st.rows[3].description == "SHELL OIL 57444"
    bad = read_statement(CARD + "someday,1,X,,1.00\n")
    assert (len(bad.rows), bad.skipped) == (4, ["row 5: not a date: 'someday'"])


def test_reads_a_generic_export_with_debit_and_credit_columns() -> None:
    st = read_statement("﻿" + GENERIC)  # a byte-order mark, as spreadsheet tools write
    assert st.layout == "generic"
    assert [r.amount_cents for r in st.rows] == [-450, 450]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("hello,world\n1,2\n", "no header row"),
        ("Date,Memo,Balance\n2026-10-02,x,1.00\n", "no header row"),
        ("x" * (MAX_BYTES + 1), "larger than"),
    ],
)
def test_unreadable_files_are_refused(text: str, message: str) -> None:
    with pytest.raises(StatementError, match=message):
        read_statement(text)


def test_bad_rows_are_skipped_with_a_reason() -> None:
    st = read_statement(GENERIC + "someday,Mystery,1.00,\n2026-10-04,No amount,,\n")
    assert len(st.rows) == 2
    assert len(st.skipped) == 2
    assert all(s.startswith("row ") for s in st.skipped)


# -- names and types -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("description", "name"),
    [
        ("CHECKCARD 1001 TRADER JOE S #552 BROOKLYN NY 24431066275", "Trader Joe's"),
        ("NETFLIX.COM 10/04 PURCHASE LOS GATOS CA", "Netflix.com"),
        ("UBER EATS PENDING SAN FRANCISCO CA", "Uber Eats"),
        ("TST* JOE S PIZZA 10/02 PURCHASE BROOKLYN NY", "Joe's Pizza"),
        ("AMAZON.COM*AB12C AMZN.COM/BILL WA", "Amazon.com"),
        ("CON ED OF NY DES:INTELL CK ID:XXXXX99 INDN:DOE J PPD", "Con Ed Of Ny"),
        ("STARBUCKS STORE 12345 NEW YORK NY", "Starbucks Store"),
        ("Zelle payment to SAM RIVERA Conf# abc123", "Zelle to Sam Rivera"),
        ('Zelle payment from JOHN DOE for "rent"; Conf# x1', "Zelle from John Doe"),
        ("BKOFAMERICA ATM 10/05 #000001234 WITHDRWL BROOKLYN NY", "ATM withdrawal"),
        ("BANK OF AMERICA CREDIT CARD Bill Payment", "Bank Of America Credit Card Bill Payment"),
        ("Corner Bakery", "Corner Bakery"),
    ],
)
def test_counterparty_names(description: str, name: str) -> None:
    assert counterparty(description) == name


@pytest.mark.parametrize(
    ("description", "cents", "account", "kind"),
    [
        ("CHECKCARD 1001 TRADER JOE S", -100, "checking", "card_debit"),
        ("Zelle payment to SAM RIVERA", -100, "checking", "zelle_out"),
        ("Zelle payment from SAM RIVERA", 100, "checking", "zelle_in"),
        ("BANK OF AMERICA CREDIT CARD Bill Payment", -100, "checking", "credit_repayment"),
        ("Online Banking transfer to SAV 1234", -100, "checking", "internal_transfer"),
        ("Online Banking transfer from CHK 9876", 100, "savings", "internal_transfer"),
        ("MONTHLY MAINTENANCE FEE", -100, "checking", "bank_fee"),
        ("BKOFAMERICA ATM 10/05 WITHDRWL", -100, "checking", "atm_withdrawal"),
        ("NORTHWIND LABS DES:PAYROLL", 100, "checking", "deposit"),
        ("CON ED OF NY DES:INTELL CK", -100, "checking", "ach_debit"),
        ("AMAZON.COM", -100, "credit_card", "card_debit"),
        ("PAYMENT - THANK YOU", 100, "credit_card", "credit_repayment"),
        ("SHELL OIL", 100, "credit_card", "card_refund"),
    ],
)
def test_transaction_types(description: str, cents: int, account: str, kind: str) -> None:
    assert transaction_type(description, cents, account) == kind


# -- merging -------------------------------------------------------------------------


def test_reimport_adds_nothing_and_keeps_identical_rows_apart() -> None:
    tz = ZoneInfo("America/New_York")
    st = read_statement(CARD)
    snap, first = merge(None, st, account_name="Card", account_type="credit_card", tz=tz,
                        owner="Me", now=NOW)  # fmt: skip
    # Two identical Amazon charges on one day are two transactions (their references differ).
    assert first.added == 4
    again, second = merge(snap, st, account_name="Card", account_type="credit_card", tz=tz,
                          owner="Me", now=NOW)  # fmt: skip
    assert (second.added, second.unchanged) == (0, 4)
    assert [t.id for t in again.transactions] == [t.id for t in snap.transactions]
    assert {t.initiated_at.hour for t in snap.transactions} == {12}
    assert snap.source == SOURCE


def test_identical_rows_without_references_are_counted_by_occurrence() -> None:
    text = GENERIC + "2026-10-02,Corner Bakery,4.50,\n"
    tz = ZoneInfo("UTC")
    snap, result = merge(None, read_statement(text), account_name="A", account_type="checking",
                         tz=tz, owner="Me")  # fmt: skip
    assert result.added == 3
    assert len({t.id for t in snap.transactions}) == 3


def test_an_older_statement_never_overwrites_a_newer_balance() -> None:
    tz = ZoneInfo("UTC")
    newer, _ = merge(None, read_statement(CHECKING), account_name="Chk", account_type="checking",
                     tz=tz, owner="Me")  # fmt: skip
    older_text = CHECKING.replace("10/", "09/").replace("3,189.55", "777.00")
    merged, result = merge(newer, read_statement(older_text), account_name="Chk",
                           account_type="checking", tz=tz, owner="Me")  # fmt: skip
    assert result.added == 6
    assert merged.accounts[0].balance.amount == 318955


def test_merge_refuses_another_source_and_unknown_types() -> None:
    tz = ZoneInfo("UTC")
    st = read_statement(CHECKING)
    snap, _ = merge(None, st, account_name="A", account_type="checking", tz=tz, owner="Me")
    other = snap.model_copy(update={"source": "rho-sandbox"})
    with pytest.raises(StatementError, match="another source"):
        merge(other, st, account_name="A", account_type="checking", tz=tz, owner="Me")
    with pytest.raises(StatementError, match="account type"):
        merge(None, st, account_name="A", account_type="brokerage", tz=tz, owner="Me")


# -- into a workspace ----------------------------------------------------------------


def test_import_creates_a_personal_workspace_and_audits_without_content(tmp_path: Path) -> None:
    result = _import(tmp_path)
    ws = Workspace(tmp_path)
    assert load_settings(ws).profile == "personal"
    assert ws.snapshot().source == SOURCE
    events = [json.loads(line) for line in ws.audit.path.read_text().splitlines()]
    assert [e["event"] for e in events] == ["settings_changed", "statement_imported"]
    imported = events[-1]["data"]
    assert imported["added"] == 6
    assert len(imported["sha256"]) == 64
    # The audit log says what was imported, never what the statement said.
    log = ws.audit.path.read_text()
    assert "TRADER" not in log
    assert "Trader" not in log
    assert (result.layout, result.account_type, result.balance_cents) == (
        "bofa_deposit",
        "checking",
        318955,
    )


def test_a_second_account_joins_the_same_workspace(tmp_path: Path) -> None:
    _import(tmp_path)
    _import(tmp_path, CARD, account_name="BofA card")
    snap = Workspace(tmp_path).snapshot()
    assert sorted(a.account_type for a in snap.accounts) == ["checking", "credit_card"]
    assert len(snap.transactions) == 10


def test_a_file_that_cannot_be_read_leaves_no_workspace(tmp_path: Path) -> None:
    with pytest.raises(StatementError):
        _import(tmp_path, "not,a,statement\n")
    assert not Workspace(tmp_path).exists()
    with pytest.raises(StatementError, match="no transactions"):
        _import(tmp_path, "Date,Description,Amount\n")
    with pytest.raises(StatementError, match="name"):
        _import(tmp_path, account_name="   ")
    assert not Workspace(tmp_path).exists()


def test_the_demo_workspace_refuses_imports(tmp_path: Path) -> None:
    create_demo(tmp_path).run()
    with pytest.raises(StatementError, match="another source"):
        _import(tmp_path)


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_imports_are_refused_inside_a_repository_that_would_commit_them(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S603, S607
    assert tracked_by_git(tmp_path)
    with pytest.raises(StatementError, match="git repository"):
        _import(tmp_path)
    assert not Workspace(tmp_path).exists()
    (tmp_path / ".gitignore").write_text(".tally/\n")
    assert not tracked_by_git(tmp_path)
    assert _import(tmp_path).added == 6
