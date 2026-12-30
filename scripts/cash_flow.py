"""Report current-month money in, money out, and net for checking 5744 and credit cards.

Requires an unlocked database: set CODE to a current authenticator code, or unlock
via the UI / POST /v1/session first. Strips connection strings from errors so a
failure does not print credentials.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import date
from decimal import Decimal

from sqlalchemy.exc import SQLAlchemyError

from ledger.config import get_settings
from ledger.db.engine import init_db, reader_session_scope, reset_engine, session_scope
from ledger.services.auth import (
    AuthenticatorNotEnrolled,
    FactorKeyMissing,
    InvalidCode,
    accept_code,
    issue_session,
)
from ledger.services.cash_flow import CashFlowError, CashFlowReport, load_cash_flow
from ledger.services.db_lock import DatabaseLocked, ReaderRoleError, activate_reader_from_sessions

_URL = re.compile(r"postgres(?:ql)?(?:\+\w+)?://\S+", re.IGNORECASE)
_MONEY = Decimal("0.01")
_MAX_WIDTH = 40


def _safe(message: str) -> str:
    return _URL.sub("postgresql://…", message)


def _unlock() -> None:
    get_settings.cache_clear()
    reset_engine()
    init_db()
    code = os.environ.get("CODE", "").strip()
    with session_scope() as db:
        if code:
            accept_code(db, code)
            issue_session(db)
            return
        if activate_reader_from_sessions(db):
            return
    raise DatabaseLocked(
        "Database is locked. Unlock with CODE=123456 make cash-flow "
        "(use the current authenticator code)."
    )


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Report monthly cash flow")
    parser.add_argument("--month", help="Calendar month as YYYY-MM (default: current month)")
    return parser.parse_args(argv)


def _money(value: Decimal) -> str:
    return f"{value.quantize(_MONEY)}"


def _cell(value: object) -> str:
    text_value = str(value).replace("\n", " ")
    if len(text_value) > _MAX_WIDTH:
        return text_value[: _MAX_WIDTH - 1] + "…"
    return text_value


def _print_table(headers: list[str], rows: list[list[str]]) -> None:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    def line(cells: list[str]) -> str:
        return "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(cells))

    print(line(headers), flush=True)
    print(line(["-" * width for width in widths]), flush=True)
    for row in rows:
        print(line(row), flush=True)
    print(f"({len(rows)} rows)", flush=True)


def _print_report(report: CashFlowReport) -> None:
    print(f"Cash flow for {report.label}", flush=True)
    _print_table(
        ["money_in", "money_out", "net"],
        [[_money(report.money_in), _money(report.money_out), _money(report.net)]],
    )
    if report.excluded:
        print("", flush=True)
        print("Excluded transfers:", flush=True)
        _print_table(
            ["Date", "Account", "Description", "Amount", "Reason"],
            [
                [
                    row.posted_on.isoformat(),
                    _cell(row.account_label),
                    _cell(row.description),
                    _money(row.amount),
                    row.reason,
                ]
                for row in report.excluded
            ],
        )
    if report.bilt_billpay:
        print("", flush=True)
        print("Bilt BillPay (9604) posted transactions:", flush=True)
        _print_table(
            ["Date", "Description", "Amount"],
            [
                [row.posted_on.isoformat(), _cell(row.description), _money(row.amount)]
                for row in report.bilt_billpay
            ],
        )


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parse_args(sys.argv[1:] if argv is None else argv)
        _unlock()
        with reader_session_scope() as db:
            report = load_cash_flow(db, today=date.today(), month=args.month)
        _print_report(report)
        return 0
    except CashFlowError as exc:
        print(str(exc), file=sys.stderr, flush=True)
        return 1
    except (
        InvalidCode,
        AuthenticatorNotEnrolled,
        FactorKeyMissing,
        ReaderRoleError,
        DatabaseLocked,
    ) as exc:
        print(str(exc), file=sys.stderr, flush=True)
        return 1
    except SQLAlchemyError as exc:
        print(_safe(str(exc.__cause__ or exc)), file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
