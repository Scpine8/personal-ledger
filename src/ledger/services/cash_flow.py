from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ledger.db.models import Account, CashTransaction, InvestmentTransaction, Item
from ledger.services.amex_credits import is_card_payment

CHECKING_MASK = "5744"
WEALTHFRONT_CASH_MASK = "2546"
BILT_BILLPAY_MASK = "9604"
PAIR_WINDOW_DAYS = 5

_ZERO = Decimal("0")
_CENT = Decimal("0.01")
_INVESTMENT_TYPES = frozenset({"investment", "brokerage"})
_CASH_MOVE_TYPES = frozenset({"cash", "transfer"})
_CASH_MOVE_SUBTYPES = frozenset(
    {"contribution", "deposit", "withdrawal", "distribution", "transfer"}
)
_INVESTMENT_NAME = re.compile(
    r"("
    r"\bfidelity\b|"
    r"\bschwab\b|"
    r"\brobinhood\b|"
    r"e\*?trade|"
    r"morgan stanley|"
    r"\bwealthfront\b"
    r")",
    re.IGNORECASE,
)
_WEALTHFRONT_NAME = re.compile(r"\bwealthfront\b", re.IGNORECASE)
_CARD_PAYMENT_NAME = re.compile(
    r"("
    r"american express|"
    r"\bamex\b|"
    r"capital one|"
    r"\bbilt\b|"
    r"credit crd|"
    r"credit card|"
    r"crcardpmt|"
    r"cardpmt|"
    r"\bepayment\b|"
    r"\bautopay\b"
    r")",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CashFlowTxn:
    id: str
    account_id: str
    posted_on: date
    amount: Decimal
    name: str
    merchant_name: str | None
    category_primary: str | None
    category_detailed: str | None
    account_label: str
    account_mask: str | None
    account_type: str
    institution_name: str | None


@dataclass(frozen=True)
class InvestmentCashMove:
    id: str
    account_id: str
    posted_on: date
    amount: Decimal
    name: str
    type: str | None
    subtype: str | None
    account_label: str


@dataclass(frozen=True)
class ExcludedTransfer:
    posted_on: date
    description: str
    amount: Decimal
    reason: str
    account_label: str


@dataclass(frozen=True)
class BillPayRow:
    posted_on: date
    description: str
    amount: Decimal


@dataclass(frozen=True)
class CashFlowReport:
    start: date
    end: date
    label: str
    money_in: Decimal
    money_out: Decimal
    net: Decimal
    excluded: tuple[ExcludedTransfer, ...]
    bilt_billpay: tuple[BillPayRow, ...]


class CashFlowError(ValueError):
    """Raised when cash-flow inputs cannot be evaluated."""


def month_window(today: date, month: str | None = None) -> tuple[date, date, str]:
    if month:
        try:
            year_text, month_text = month.split("-", 1)
            year = int(year_text)
            month_number = int(month_text)
            start = date(year, month_number, 1)
        except ValueError as exc:
            raise CashFlowError("MONTH must be YYYY-MM") from exc
    else:
        start = date(today.year, today.month, 1)
    last_day = calendar.monthrange(start.year, start.month)[1]
    end = date(start.year, start.month, last_day)
    return start, end, start.strftime("%b %Y")


def evaluate_cash_flow(
    *,
    start: date,
    end: date,
    label: str,
    checking: list[CashFlowTxn],
    wealthfront_cash: list[CashFlowTxn],
    cards: list[CashFlowTxn],
    investment_moves: list[InvestmentCashMove],
    bilt_billpay: list[BillPayRow] | None = None,
) -> CashFlowReport:
    checking_in_ids = _pair_checking_to_cash(
        [row for row in checking if row.amount < 0],
        [row for row in wealthfront_cash if row.amount > 0],
    )
    checking_out_wf_ids = _pair_checking_to_cash(
        [row for row in checking if row.amount > 0],
        [row for row in wealthfront_cash if row.amount < 0],
    )
    checking_out_card_ids = _pair_checking_to_cash(
        [row for row in checking if row.amount > 0],
        [row for row in cards if row.amount < 0],
    )
    checking_in_inv_ids = _pair_checking_to_investment(
        [row for row in checking if row.amount < 0],
        [row for row in investment_moves if row.amount > 0],
    )
    checking_out_inv_ids = _pair_checking_to_investment(
        [row for row in checking if row.amount > 0],
        [row for row in investment_moves if row.amount < 0],
    )
    card_payment_ids = set(checking_out_card_ids.values())

    money_in = _ZERO
    money_out = _ZERO
    excluded: list[ExcludedTransfer] = []

    for row in checking:
        if row.posted_on < start or row.posted_on > end or row.amount == 0:
            continue
        if row.amount < 0:
            reason = _checking_in_exclusion(
                row,
                paired_wealthfront=row.id in checking_in_ids,
                paired_investment=row.id in checking_in_inv_ids,
            )
            if reason:
                excluded.append(_excluded(row, reason))
                continue
            money_in += -row.amount
            continue
        reason = _checking_out_exclusion(
            row,
            paired_wealthfront=row.id in checking_out_wf_ids,
            paired_investment=row.id in checking_out_inv_ids,
            paired_card=row.id in checking_out_card_ids,
        )
        if reason:
            excluded.append(_excluded(row, reason))
            continue
        money_out += row.amount

    for row in cards:
        if row.posted_on < start or row.posted_on > end or row.amount == 0:
            continue
        if row.amount < 0 and _is_card_payment_row(row, paired=row.id in card_payment_ids):
            excluded.append(_excluded(row, "credit card payment"))
            continue
        money_out += row.amount

    excluded.sort(key=lambda item: (item.posted_on, item.account_label, item.description))
    return CashFlowReport(
        start=start,
        end=end,
        label=label,
        money_in=money_in,
        money_out=money_out,
        net=money_in - money_out,
        excluded=tuple(excluded),
        bilt_billpay=tuple(bilt_billpay or ()),
    )


def load_cash_flow(session: Session, *, today: date, month: str | None = None) -> CashFlowReport:
    start, end, label = month_window(today, month)
    window_start = start - timedelta(days=PAIR_WINDOW_DAYS)
    window_end = end + timedelta(days=PAIR_WINDOW_DAYS)
    accounts = list(
        session.scalars(select(Account).where(Account.status == "open")).all()
    )
    items = {
        item.id: item
        for item in session.scalars(select(Item)).all()
    }
    checking_ids = [
        account.id
        for account in accounts
        if _is_checking_5744(account, items.get(account.item_id))
    ]
    if not checking_ids:
        raise CashFlowError("Bank of America Checking 5744 is not linked")
    wealthfront_ids = [
        account.id
        for account in accounts
        if _is_wealthfront_cash(account, items.get(account.item_id))
    ]
    card_ids = [account.id for account in accounts if account.type == "credit"]
    investment_ids = [account.id for account in accounts if account.type in _INVESTMENT_TYPES]
    billpay_ids = [
        account.id
        for account in accounts
        if _is_bilt_billpay(account, items.get(account.item_id))
    ]
    labels = {account.id: _account_label(account) for account in accounts}

    checking = _load_cash_rows(session, checking_ids, window_start, window_end, labels, items, accounts)
    wealthfront_cash = _load_cash_rows(
        session, wealthfront_ids, window_start, window_end, labels, items, accounts
    )
    cards = _load_cash_rows(session, card_ids, window_start, window_end, labels, items, accounts)
    investment_moves = _load_investment_moves(
        session, investment_ids, window_start, window_end, labels
    )
    bilt_billpay = _load_billpay_rows(session, billpay_ids)
    return evaluate_cash_flow(
        start=start,
        end=end,
        label=label,
        checking=checking,
        wealthfront_cash=wealthfront_cash,
        cards=cards,
        investment_moves=investment_moves,
        bilt_billpay=bilt_billpay,
    )


def _checking_in_exclusion(
    row: CashFlowTxn, *, paired_wealthfront: bool, paired_investment: bool
) -> str | None:
    if paired_wealthfront:
        return "transfer from Wealthfront Cash"
    if paired_investment:
        return "transfer from investment account"
    detailed = (row.category_detailed or "").upper()
    if detailed == "TRANSFER_IN_INVESTMENT_AND_RETIREMENT_FUNDS":
        return "transfer from investment account"
    if detailed == "TRANSFER_IN_SAVINGS" and _looks_like_wealthfront(row):
        return "transfer from Wealthfront Cash"
    if _looks_like_investment(row):
        return "transfer from investment account"
    return None


def _checking_out_exclusion(
    row: CashFlowTxn,
    *,
    paired_wealthfront: bool,
    paired_investment: bool,
    paired_card: bool,
) -> str | None:
    if paired_card:
        return "credit card payment"
    if paired_wealthfront:
        return "transfer to Wealthfront Cash"
    if paired_investment:
        return "transfer to investment account"
    detailed = (row.category_detailed or "").upper()
    primary = (row.category_primary or "").upper()
    if detailed == "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT" or (
        primary == "LOAN_PAYMENTS" and "CREDIT_CARD" in detailed
    ):
        return "credit card payment"
    if _looks_like_card_payment(row):
        return "credit card payment"
    if detailed == "TRANSFER_OUT_INVESTMENT_AND_RETIREMENT_FUNDS":
        return "transfer to investment account"
    if detailed == "TRANSFER_OUT_SAVINGS" and _looks_like_wealthfront(row):
        return "transfer to Wealthfront Cash"
    if _looks_like_investment(row):
        return "transfer to investment account"
    return None


def _is_card_payment_row(row: CashFlowTxn, *, paired: bool) -> bool:
    if paired:
        return True
    if is_card_payment(row.name, row.merchant_name):
        return True
    detailed = (row.category_detailed or "").upper()
    return detailed == "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"


def _looks_like_investment(row: CashFlowTxn) -> bool:
    return bool(_INVESTMENT_NAME.search(_haystack(row)))


def _looks_like_wealthfront(row: CashFlowTxn) -> bool:
    return bool(_WEALTHFRONT_NAME.search(_haystack(row)))


def _looks_like_card_payment(row: CashFlowTxn) -> bool:
    haystack = _haystack(row)
    if is_card_payment(row.name, row.merchant_name):
        return True
    return bool(_CARD_PAYMENT_NAME.search(haystack))


def _pair_checking_to_cash(
    checking_rows: list[CashFlowTxn], counterparts: list[CashFlowTxn]
) -> dict[str, str]:
    return _pair(
        [(row.id, row.posted_on, _cents(row.amount)) for row in checking_rows],
        [(row.id, row.posted_on, _cents(row.amount)) for row in counterparts],
    )


def _pair_checking_to_investment(
    checking_rows: list[CashFlowTxn], counterparts: list[InvestmentCashMove]
) -> dict[str, str]:
    return _pair(
        [(row.id, row.posted_on, _cents(row.amount)) for row in checking_rows],
        [(row.id, row.posted_on, _cents(row.amount)) for row in counterparts],
    )


def _pair(
    left: list[tuple[str, date, Decimal]], right: list[tuple[str, date, Decimal]]
) -> dict[str, str]:
    used: set[str] = set()
    pairs: dict[str, str] = {}
    for left_id, left_on, left_amount in sorted(left, key=lambda item: (item[1], item[0])):
        candidates = [
            item
            for item in right
            if item[0] not in used
            and item[2] == left_amount
            and abs((item[1] - left_on).days) <= PAIR_WINDOW_DAYS
        ]
        if not candidates:
            continue
        best = min(candidates, key=lambda item: (abs((item[1] - left_on).days), item[0]))
        used.add(best[0])
        pairs[left_id] = best[0]
    return pairs


def _load_cash_rows(
    session: Session,
    account_ids: list[str],
    start: date,
    end: date,
    labels: dict[str, str],
    items: dict[str, Item],
    accounts: list[Account],
) -> list[CashFlowTxn]:
    if not account_ids:
        return []
    accounts_by_id = {account.id: account for account in accounts}
    rows = session.scalars(
        select(CashTransaction)
        .where(
            CashTransaction.account_id.in_(account_ids),
            CashTransaction.pending.is_(False),
            CashTransaction.posted_on >= start,
            CashTransaction.posted_on <= end,
        )
        .order_by(CashTransaction.posted_on, CashTransaction.id)
    ).all()
    loaded: list[CashFlowTxn] = []
    for txn in rows:
        account = accounts_by_id[txn.account_id]
        item = items.get(account.item_id)
        loaded.append(
            CashFlowTxn(
                id=txn.id,
                account_id=txn.account_id,
                posted_on=txn.posted_on,
                amount=txn.amount,
                name=txn.name,
                merchant_name=txn.merchant_name,
                category_primary=txn.category_primary,
                category_detailed=txn.category_detailed,
                account_label=labels[txn.account_id],
                account_mask=account.mask,
                account_type=account.type,
                institution_name=item.institution_name if item else None,
            )
        )
    return loaded


def _load_investment_moves(
    session: Session,
    account_ids: list[str],
    start: date,
    end: date,
    labels: dict[str, str],
) -> list[InvestmentCashMove]:
    if not account_ids:
        return []
    rows = session.scalars(
        select(InvestmentTransaction)
        .where(
            InvestmentTransaction.account_id.in_(account_ids),
            InvestmentTransaction.posted_on >= start,
            InvestmentTransaction.posted_on <= end,
        )
        .order_by(InvestmentTransaction.posted_on, InvestmentTransaction.id)
    ).all()
    moves: list[InvestmentCashMove] = []
    for txn in rows:
        if not _is_investment_cash_move(txn.type, txn.subtype):
            continue
        moves.append(
            InvestmentCashMove(
                id=txn.id,
                account_id=txn.account_id,
                posted_on=txn.posted_on,
                amount=txn.amount,
                name=txn.name,
                type=txn.type,
                subtype=txn.subtype,
                account_label=labels[txn.account_id],
            )
        )
    return moves


def _load_billpay_rows(session: Session, account_ids: list[str]) -> list[BillPayRow]:
    if not account_ids:
        return []
    rows = session.scalars(
        select(CashTransaction)
        .where(
            CashTransaction.account_id.in_(account_ids),
            CashTransaction.pending.is_(False),
        )
        .order_by(CashTransaction.posted_on.desc(), CashTransaction.id.desc())
    ).all()
    return [
        BillPayRow(
            posted_on=txn.posted_on,
            description=txn.merchant_name or txn.name,
            amount=txn.amount,
        )
        for txn in rows
    ]


def _is_investment_cash_move(txn_type: str | None, subtype: str | None) -> bool:
    type_key = (txn_type or "").strip().lower()
    subtype_key = (subtype or "").strip().lower()
    return type_key in _CASH_MOVE_TYPES or subtype_key in _CASH_MOVE_SUBTYPES


def _is_checking_5744(account: Account, item: Item | None) -> bool:
    institution = (item.institution_name or "") if item else ""
    return (
        account.mask == CHECKING_MASK
        and account.subtype == "checking"
        and "bank of america" in institution.lower()
    )


def _is_wealthfront_cash(account: Account, item: Item | None) -> bool:
    institution = (item.institution_name or "") if item else ""
    if account.mask == WEALTHFRONT_CASH_MASK:
        return True
    return "wealthfront" in institution.lower() and account.type == "depository"


def _is_bilt_billpay(account: Account, item: Item | None) -> bool:
    institution = (item.institution_name or "") if item else ""
    if account.mask == BILT_BILLPAY_MASK:
        return True
    return "bilt" in institution.lower() and account.type == "depository"


def _account_label(account: Account) -> str:
    if account.mask:
        return f"{account.name} ({account.mask})"
    return account.name


def _excluded(row: CashFlowTxn, reason: str) -> ExcludedTransfer:
    return ExcludedTransfer(
        posted_on=row.posted_on,
        description=row.merchant_name or row.name,
        amount=row.amount,
        reason=reason,
        account_label=row.account_label,
    )


def _haystack(row: CashFlowTxn) -> str:
    return f"{row.name} {row.merchant_name or ''}".strip()


def _cents(amount: Decimal) -> Decimal:
    return abs(amount).quantize(_CENT)
