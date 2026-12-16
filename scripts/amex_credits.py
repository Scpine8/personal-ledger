"""Sync American Express and report Gold and Platinum statement credits for a calendar year.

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
from ledger.db.models import Item
from ledger.providers.factory import get_provider, reset_provider
from ledger.services.amex_credits import (
    AccountCreditsReport,
    CreditsReport,
    evaluate_credits,
    list_amex_items,
    load_amex_accounts,
    load_amex_credit_rows,
)
from ledger.services.auth import (
    AuthenticatorNotEnrolled,
    FactorKeyMissing,
    InvalidCode,
    accept_code,
    issue_session,
)
from ledger.services.db_lock import DatabaseLocked, ReaderRoleError, activate_reader_from_sessions
from ledger.services.sync import sync_item

_URL = re.compile(r"postgres(?:ql)?(?:\+\w+)?://\S+", re.IGNORECASE)
_MONEY = Decimal("0.01")
_PRODUCT_TITLE = {"platinum": "Platinum", "gold": "Gold", "other": "Other Amex"}


def _safe(message: str) -> str:
    return _URL.sub("postgresql://…", message)


def _unlock() -> None:
    get_settings.cache_clear()
    reset_engine()
    reset_provider()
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
        "Database is locked. Unlock with CODE=123456 make amex-credits "
        "(use the current authenticator code)."
    )


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Report Amex Gold and Platinum statement credits")
    parser.add_argument("--year", type=int, default=date.today().year)
    parser.add_argument("--no-sync", action="store_true")
    return parser.parse_args(argv)


def _money(value: Decimal) -> str:
    return f"${value.quantize(_MONEY)}"


def _print_report(report: CreditsReport) -> None:
    products = {account.product for account in report.accounts}
    print(
        f"Amex Gold and Platinum credits for {report.year} (as of {report.as_of.isoformat()})",
        flush=True,
    )
    if "platinum" not in products:
        print("No Platinum Card linked.", flush=True)
    if "gold" not in products:
        print("No Gold Card linked.", flush=True)
    if not report.accounts:
        return

    for index, account in enumerate(report.accounts):
        if index:
            print("", flush=True)
        _print_account(account, report.year)


def _print_account(account: AccountCreditsReport, year: int) -> None:
    title = _PRODUCT_TITLE[account.product]
    print(f"{title}: {account.account_label}", flush=True)
    if account.benefits:
        _print_table(
            ["Benefit", "Cadence", "Current Period", "YTD / Cap", "Remaining", "Status"],
            [
                [
                    usage.benefit.name,
                    usage.benefit.cadence,
                    f"{_money(usage.period_accrued)} / {_money(usage.benefit.period_cap)} ({usage.period_label})",
                    f"{_money(usage.ytd_accrued)} / {_money(usage.benefit.annual_cap)}",
                    _money(usage.ytd_remaining),
                    usage.status,
                ]
                for usage in account.benefits
            ],
        )
    matched = [row for usage in account.benefits for row in usage.transactions]
    if matched:
        print("", flush=True)
        print("Matched credits:", flush=True)
        _print_table(
            ["Date", "Benefit", "Description", "Amount"],
            [
                [row.posted_on.isoformat(), row.benefit_key or "", row.description, _money(row.amount)]
                for usage in account.benefits
                for row in usage.transactions
            ],
        )
    if account.unmatched:
        print("", flush=True)
        print("Unmatched credits:", flush=True)
        _print_table(
            ["Date", "Description", "Amount"],
            [
                [row.posted_on.isoformat(), row.description, _money(row.amount)]
                for row in account.unmatched
            ],
        )
    elif not account.benefits:
        print(f"No statement-credit catalog for this {year} account.", flush=True)
    for note in account.notes:
        print("", flush=True)
        print(note, flush=True)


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


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parse_args(sys.argv[1:] if argv is None else argv)
        _unlock()
        targets: list[tuple[str, str]] = []
        with reader_session_scope() as db:
            targets = [
                (item.id, item.institution_name or item.id) for item in list_amex_items(db)
            ]
        if not targets:
            print("No linked American Express institution.", flush=True)
            return 0

        if not args.no_sync:
            finance = get_provider()
            for item_id, label in targets:
                print(f"Syncing {label}…", flush=True)
                with reader_session_scope() as db:
                    item = db.get(Item, item_id)
                    if item is None or item.status == "closed" or not item.access_token:
                        continue
                    result = sync_item(db, finance, item)
                print(
                    f"\u2713 {label} finished syncing "
                    f"({result.accounts} accounts, "
                    f"{result.transactions_upserted} txns upserted, "
                    f"{result.transactions_removed} removed)",
                    flush=True,
                )

        with reader_session_scope() as db:
            accounts = load_amex_accounts(db)
            rows = load_amex_credit_rows(db, args.year)
            report = evaluate_credits(rows, year=args.year, today=date.today(), accounts=accounts)
        _print_report(report)
        return 0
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
