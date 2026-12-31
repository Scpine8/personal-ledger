"""Sync all active linked institutions as ledger_reader and mirror the UI sync modal.

Requires an unlocked database: set CODE to a current authenticator code, or unlock
via the UI / POST /v1/session first. Strips connection strings from errors so a
failure does not print credentials.
"""

from __future__ import annotations

import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ledger.config import get_settings
from ledger.db.engine import init_db, reader_session_scope, reset_engine, session_scope
from ledger.db.models import Account, Item
from ledger.providers.base import FinanceProvider
from ledger.providers.errors import ProviderError, provider_error_from_exception
from ledger.providers.factory import get_provider, reset_provider
from ledger.services.auth import (
    AuthenticatorNotEnrolled,
    FactorKeyMissing,
    InvalidCode,
    accept_code,
    issue_session,
)
from ledger.services.db_lock import DatabaseLocked, ReaderRoleError, activate_reader_from_sessions
from ledger.services.sync import SyncResult, list_items, sync_item

_URL = re.compile(r"postgres(?:ql)?(?:\+\w+)?://\S+", re.IGNORECASE)
_MAX_WORKERS = 2  # matches engine.py pool_size=2, max_overflow=0


@dataclass(frozen=True)
class _SyncTarget:
    item_id: str
    label: str
    account_labels: tuple[str, ...]


@dataclass(frozen=True)
class _SyncFailure:
    label: str
    error_code: str
    error_message: str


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
        "Database is locked. Unlock with CODE=123456 make sync-all "
        "(use the current authenticator code)."
    )


def _format_account(account: Account) -> str:
    if account.mask:
        return f"{account.name} ({account.mask})"
    return account.name


def _active_targets() -> list[_SyncTarget]:
    with reader_session_scope() as db:
        items = [
            item
            for item in list_items(db)
            if item.status != "closed" and bool(item.access_token)
        ]
        items.sort(key=lambda item: ((item.institution_name or "").lower(), item.created_at))
        if not items:
            return []

        open_accounts = list(
            db.scalars(
                select(Account)
                .where(
                    Account.item_id.in_([item.id for item in items]),
                    Account.status != "closed",
                )
                .order_by(Account.name, Account.mask)
            ).all()
        )
        accounts_by_item: dict[str, list[str]] = {}
        for account in open_accounts:
            accounts_by_item.setdefault(account.item_id, []).append(_format_account(account))

        return [
            _SyncTarget(
                item_id=item.id,
                label=item.institution_name or item.provider_item_id or item.id,
                account_labels=tuple(accounts_by_item.get(item.id, ())),
            )
            for item in items
        ]


def _print_fetching(targets: list[_SyncTarget]) -> None:
    inst_word = "institution" if len(targets) == 1 else "institutions"
    total_accounts = sum(len(target.account_labels) for target in targets)
    if total_accounts:
        acct_word = "account" if total_accounts == 1 else "accounts"
        print(f"Syncing {len(targets)} {inst_word} ({total_accounts} {acct_word}):", flush=True)
    else:
        print(f"Syncing {len(targets)} {inst_word}:", flush=True)
    for target in targets:
        if target.account_labels:
            print(f"  - {target.label}: {', '.join(target.account_labels)}", flush=True)
        else:
            print(f"  - {target.label}", flush=True)


def _sync_one(target: _SyncTarget, finance: FinanceProvider) -> SyncResult:
    try:
        with reader_session_scope() as db:
            item = db.get(Item, target.item_id)
            if item is None or item.status == "closed" or not item.access_token:
                return SyncResult(target.item_id, 0, 0, 0, 0, 0)
            return sync_item(db, finance, item)
    except Exception as exc:
        parsed = provider_error_from_exception(exc)
        parsed = ProviderError(_safe(parsed.error_code), _safe(parsed.error_message))
        try:
            with reader_session_scope() as err_db:
                failed_item = err_db.get(Item, target.item_id)
                if failed_item is not None:
                    failed_item.status = "error"
                    failed_item.error = parsed.summary()
        except Exception:  # noqa: BLE001 — best-effort error persistence
            pass
        raise parsed from exc


def main() -> int:
    try:
        _unlock()
        targets = _active_targets()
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

    if not targets:
        print("No open accounts to sync.", flush=True)
        return 0

    _print_fetching(targets)

    finance = get_provider()
    failures: list[_SyncFailure] = []
    workers = min(len(targets), _MAX_WORKERS)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_sync_one, target, finance): target for target in targets}
        for future in as_completed(futures):
            target = futures[future]
            try:
                result = future.result()
            except Exception as exc:  # noqa: BLE001 — collect per-item error and continue
                parsed = provider_error_from_exception(exc)
                failures.append(
                    _SyncFailure(
                        label=target.label,
                        error_code=_safe(parsed.error_code),
                        error_message=_safe(parsed.error_message),
                    )
                )
                continue

            print(
                f"\u2713 {target.label} finished syncing "
                f"({result.accounts} accounts, "
                f"{result.transactions_upserted} txns upserted, "
                f"{result.transactions_removed} removed, "
                f"{result.holdings} holdings, "
                f"{result.investment_transactions} investment txns)",
                flush=True,
            )

    if failures:
        failures.sort(key=lambda failure: failure.label.lower())
        print("Sync errors:", file=sys.stderr, flush=True)
        for failure in failures:
            print(f"\u2715 {failure.label}", file=sys.stderr, flush=True)
            if failure.error_code:
                print(f"  error_code: {failure.error_code}", file=sys.stderr, flush=True)
            print(f"  error_message: {failure.error_message}", file=sys.stderr, flush=True)
        return 1

    print("All accounts synced.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
