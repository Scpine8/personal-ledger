from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ledger.db.models import Account, CashTransaction, Item

Cadence = Literal["monthly", "quarterly", "semiannual", "annual"]
CardProduct = Literal["platinum", "gold", "other"]

_ZERO = Decimal("0")
_PAYMENT = re.compile(
    r"("
    r"\bautopay\b|"
    r"\bonline payment\b|"
    r"\bmobile payment\b|"
    r"\bpayment received\b|"
    r"payment[\s\-]+thank you|"
    r"\bthank you\b"
    r")",
    re.IGNORECASE,
)
_GOLD_NAME = re.compile(r"\bgold\b", re.IGNORECASE)


def _rx(*patterns: str) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(pattern, re.IGNORECASE) for pattern in patterns)


@dataclass(frozen=True)
class CardBenefit:
    key: str
    name: str
    cadence: Cadence
    period_cap: Decimal
    annual_cap: Decimal
    patterns: tuple[re.Pattern[str], ...]
    notes: str = ""


PLATINUM_BENEFITS: tuple[CardBenefit, ...] = (
    CardBenefit(
        key="resy",
        name="Resy",
        cadence="quarterly",
        period_cap=Decimal("100"),
        annual_cap=Decimal("400"),
        patterns=_rx(r"\bresy\b"),
    ),
    CardBenefit(
        key="digital_entertainment",
        name="Digital Entertainment",
        cadence="monthly",
        period_cap=Decimal("25"),
        annual_cap=Decimal("300"),
        patterns=_rx(
            r"digital entertainment",
            r"disney\+?",
            r"\bhulu\b",
            r"\bespn\b",
            r"peacock",
            r"paramount\+?",
            r"youtube",
            r"new york times|\bnyt\b",
            r"wall street journal|\bwsj\b",
        ),
    ),
    CardBenefit(
        key="uber_one",
        name="Uber One",
        cadence="annual",
        period_cap=Decimal("120"),
        annual_cap=Decimal("120"),
        patterns=_rx(r"uber\s*one", r"uber membership"),
        notes="Platinum Uber Cash ($15/month, $200/year) posts in the Uber app, not as an Amex statement credit.",
    ),
    CardBenefit(
        key="hotel",
        name="Hotel",
        cadence="semiannual",
        period_cap=Decimal("300"),
        annual_cap=Decimal("600"),
        patterns=_rx(
            r"fine hotels",
            r"hotel collection",
            r"\bfhr\b",
            r"hotel credit",
        ),
    ),
    CardBenefit(
        key="lululemon",
        name="Lululemon",
        cadence="quarterly",
        period_cap=Decimal("75"),
        annual_cap=Decimal("300"),
        patterns=_rx(r"lululemon"),
    ),
    CardBenefit(
        key="airline",
        name="Airline Fee",
        cadence="annual",
        period_cap=Decimal("200"),
        annual_cap=Decimal("200"),
        patterns=_rx(r"airline fee", r"incidental"),
    ),
    CardBenefit(
        key="saks",
        name="Saks Fifth Avenue",
        cadence="semiannual",
        period_cap=Decimal("50"),
        annual_cap=Decimal("100"),
        patterns=_rx(r"\bsaks\b"),
    ),
    CardBenefit(
        key="clear",
        name="CLEAR+",
        cadence="annual",
        period_cap=Decimal("209"),
        annual_cap=Decimal("209"),
        patterns=_rx(r"clear\+|clear plus|\bclear me\b"),
    ),
    CardBenefit(
        key="walmart_plus",
        name="Walmart+",
        cadence="annual",
        period_cap=Decimal("155"),
        annual_cap=Decimal("155"),
        patterns=_rx(r"walmart\+|walmart plus"),
    ),
    CardBenefit(
        key="equinox",
        name="Equinox",
        cadence="annual",
        period_cap=Decimal("300"),
        annual_cap=Decimal("300"),
        patterns=_rx(r"equinox"),
    ),
    CardBenefit(
        key="oura",
        name="Oura",
        cadence="annual",
        period_cap=Decimal("200"),
        annual_cap=Decimal("200"),
        patterns=_rx(r"\boura\b"),
    ),
)

GOLD_BENEFITS: tuple[CardBenefit, ...] = (
    CardBenefit(
        key="dunkin",
        name="Dunkin'",
        cadence="monthly",
        period_cap=Decimal("7"),
        annual_cap=Decimal("84"),
        patterns=_rx(r"dunkin"),
    ),
    CardBenefit(
        key="dining",
        name="Dining",
        cadence="monthly",
        period_cap=Decimal("10"),
        annual_cap=Decimal("120"),
        patterns=_rx(
            r"grubhub",
            r"seamless",
            r"buffalo wild wings|\bbww\b",
            r"five guys",
            r"cheesecake factory",
            r"\bwonder\b",
            r"dining credit",
        ),
    ),
    CardBenefit(
        key="resy",
        name="Resy",
        cadence="semiannual",
        period_cap=Decimal("50"),
        annual_cap=Decimal("100"),
        patterns=_rx(r"\bresy\b"),
    ),
    CardBenefit(
        key="uber_cash",
        name="Uber Cash",
        cadence="monthly",
        period_cap=Decimal("10"),
        annual_cap=Decimal("120"),
        patterns=_rx(r"uber cash"),
        notes="Gold Uber Cash ($10/month, $120/year) posts in the Uber app, not as an Amex statement credit.",
    ),
)

BENEFITS_BY_PRODUCT: dict[CardProduct, tuple[CardBenefit, ...]] = {
    "platinum": PLATINUM_BENEFITS,
    "gold": GOLD_BENEFITS,
    "other": (),
}

_PRODUCT_ORDER = {"platinum": 0, "gold": 1, "other": 2}


@dataclass(frozen=True)
class CreditRow:
    posted_on: date
    name: str
    merchant_name: str | None
    amount: Decimal
    pending: bool
    account_id: str
    account_label: str
    product: CardProduct


@dataclass(frozen=True)
class AccountInfo:
    id: str
    label: str
    product: CardProduct


@dataclass(frozen=True)
class MatchedCredit:
    posted_on: date
    description: str
    amount: Decimal
    benefit_key: str | None
    account_label: str = ""


@dataclass(frozen=True)
class BenefitUsage:
    benefit: CardBenefit
    ytd_accrued: Decimal
    ytd_remaining: Decimal
    period_label: str
    period_accrued: Decimal
    period_remaining: Decimal
    status: str
    transactions: tuple[MatchedCredit, ...]


@dataclass(frozen=True)
class AccountCreditsReport:
    product: CardProduct
    account_label: str
    benefits: tuple[BenefitUsage, ...]
    unmatched: tuple[MatchedCredit, ...]
    notes: tuple[str, ...]


@dataclass(frozen=True)
class CreditsReport:
    year: int
    as_of: date
    accounts: tuple[AccountCreditsReport, ...]


def year_bounds(year: int) -> tuple[date, date]:
    return date(year, 1, 1), date(year, 12, 31)


def as_of_for_year(year: int, today: date) -> date:
    start, end = year_bounds(year)
    if today < start:
        return start
    if today > end:
        return end
    return today


def period_window(year: int, as_of: date, cadence: Cadence) -> tuple[date, date, str]:
    as_of = as_of_for_year(year, as_of)
    if cadence == "annual":
        start, end = year_bounds(year)
        return start, end, str(year)
    if cadence == "monthly":
        last_day = calendar.monthrange(year, as_of.month)[1]
        start = date(year, as_of.month, 1)
        end = date(year, as_of.month, last_day)
        return start, end, start.strftime("%b %Y")
    if cadence == "quarterly":
        quarter = (as_of.month - 1) // 3 + 1
        start_month = 3 * (quarter - 1) + 1
        end_month = start_month + 2
        start = date(year, start_month, 1)
        end = date(year, end_month, calendar.monthrange(year, end_month)[1])
        return start, end, f"Q{quarter} {year}"
    half = 1 if as_of.month <= 6 else 2
    start_month = 1 if half == 1 else 7
    end_month = 6 if half == 1 else 12
    start = date(year, start_month, 1)
    end = date(year, end_month, calendar.monthrange(year, end_month)[1])
    return start, end, f"H{half} {year}"


def is_amex_item(item: Item) -> bool:
    name = (item.institution_name or "").lower()
    return "american express" in name or "amex" in name


def amex_item_clause():
    return or_(
        Item.institution_name.ilike("%american express%"),
        Item.institution_name.ilike("%amex%"),
    )


def classify_card(name: str, official_name: str | None = None) -> CardProduct:
    haystack = f"{name} {official_name or ''}"
    if re.search(r"platinum", haystack, re.IGNORECASE):
        return "platinum"
    if _GOLD_NAME.search(haystack):
        return "gold"
    return "other"


def account_label(account: Account) -> str:
    if account.mask:
        return f"{account.name} ({account.mask})"
    return account.name


def is_card_payment(name: str, merchant_name: str | None) -> bool:
    return bool(_PAYMENT.search(_haystack(name, merchant_name)))


def match_benefit(
    name: str,
    merchant_name: str | None,
    benefits: tuple[CardBenefit, ...] = PLATINUM_BENEFITS,
) -> CardBenefit | None:
    haystack = _haystack(name, merchant_name)
    for benefit in benefits:
        if any(pattern.search(haystack) for pattern in benefit.patterns):
            return benefit
    return None


def credit_amount(amount: Decimal) -> Decimal:
    return -amount if amount < 0 else _ZERO


def evaluate_credits(
    rows: list[CreditRow],
    *,
    year: int,
    today: date,
    accounts: list[AccountInfo] | None = None,
) -> CreditsReport:
    as_of = as_of_for_year(year, today)
    infos = accounts if accounts is not None else _accounts_from_rows(rows)
    infos = sorted(infos, key=lambda info: (_PRODUCT_ORDER[info.product], info.label.lower()))
    rows_by_account: dict[str, list[CreditRow]] = {}
    for row in rows:
        rows_by_account.setdefault(row.account_id, []).append(row)

    reports = [
        _evaluate_account(info, rows_by_account.get(info.id, []), year=year, as_of=as_of)
        for info in infos
    ]
    return CreditsReport(year=year, as_of=as_of, accounts=tuple(reports))


def load_amex_accounts(session: Session) -> list[AccountInfo]:
    accounts = session.scalars(
        select(Account)
        .join(Item, Item.id == Account.item_id)
        .where(amex_item_clause(), Account.status == "open", Item.status != "closed")
        .order_by(Account.name, Account.mask)
    ).all()
    return [
        AccountInfo(
            id=account.id,
            label=account_label(account),
            product=classify_card(account.name, account.official_name),
        )
        for account in accounts
    ]


def load_amex_credit_rows(session: Session, year: int) -> list[CreditRow]:
    year_start, year_end = year_bounds(year)
    rows = session.execute(
        select(CashTransaction, Account)
        .join(Account, Account.id == CashTransaction.account_id)
        .join(Item, Item.id == Account.item_id)
        .where(
            amex_item_clause(),
            Account.status == "open",
            Item.status != "closed",
            CashTransaction.pending.is_(False),
            CashTransaction.amount < 0,
            CashTransaction.posted_on >= year_start,
            CashTransaction.posted_on <= year_end,
        )
        .order_by(CashTransaction.posted_on, CashTransaction.id)
    ).all()
    return [
        CreditRow(
            posted_on=txn.posted_on,
            name=txn.name,
            merchant_name=txn.merchant_name,
            amount=txn.amount,
            pending=txn.pending,
            account_id=account.id,
            account_label=account_label(account),
            product=classify_card(account.name, account.official_name),
        )
        for txn, account in rows
    ]


def list_amex_items(session: Session) -> list[Item]:
    return [
        item
        for item in session.scalars(
            select(Item).where(Item.status != "closed", Item.access_token != "").order_by(Item.created_at)
        ).all()
        if is_amex_item(item)
    ]


def _accounts_from_rows(rows: list[CreditRow]) -> list[AccountInfo]:
    seen: dict[str, AccountInfo] = {}
    for row in rows:
        seen.setdefault(row.account_id, AccountInfo(row.account_id, row.account_label, row.product))
    return list(seen.values())


def _evaluate_account(
    account: AccountInfo,
    rows: list[CreditRow],
    *,
    year: int,
    as_of: date,
) -> AccountCreditsReport:
    benefits = BENEFITS_BY_PRODUCT[account.product]
    year_start, year_end = year_bounds(year)
    grouped: dict[str, list[MatchedCredit]] = {benefit.key: [] for benefit in benefits}
    unmatched: list[MatchedCredit] = []

    for row in rows:
        if row.pending or row.amount >= 0:
            continue
        if row.posted_on < year_start or row.posted_on > year_end:
            continue
        if is_card_payment(row.name, row.merchant_name):
            continue
        matched = MatchedCredit(
            posted_on=row.posted_on,
            description=row.merchant_name or row.name,
            amount=credit_amount(row.amount),
            benefit_key=None,
            account_label=account.label,
        )
        benefit = match_benefit(row.name, row.merchant_name, benefits)
        if benefit is None:
            unmatched.append(matched)
            continue
        grouped[benefit.key].append(
            MatchedCredit(
                posted_on=matched.posted_on,
                description=matched.description,
                amount=matched.amount,
                benefit_key=benefit.key,
                account_label=account.label,
            )
        )

    usages: list[BenefitUsage] = []
    notes: list[str] = []
    for benefit in benefits:
        period_start, period_end, period_label = period_window(year, as_of, benefit.cadence)
        credits = tuple(sorted(grouped[benefit.key], key=lambda item: (item.posted_on, item.description)))
        ytd = sum((item.amount for item in credits), _ZERO)
        period = sum(
            (item.amount for item in credits if period_start <= item.posted_on <= period_end),
            _ZERO,
        )
        usages.append(
            BenefitUsage(
                benefit=benefit,
                ytd_accrued=ytd,
                ytd_remaining=max(_ZERO, benefit.annual_cap - ytd),
                period_label=period_label,
                period_accrued=period,
                period_remaining=max(_ZERO, benefit.period_cap - period),
                status=_status(period, benefit.period_cap, ytd),
                transactions=credits,
            )
        )
        if benefit.notes:
            notes.append(benefit.notes)

    return AccountCreditsReport(
        product=account.product,
        account_label=account.label,
        benefits=tuple(usages),
        unmatched=tuple(sorted(unmatched, key=lambda item: (item.posted_on, item.description))),
        notes=tuple(dict.fromkeys(notes)),
    )


def _status(period_accrued: Decimal, period_cap: Decimal, ytd_accrued: Decimal) -> str:
    if period_accrued <= 0 and ytd_accrued <= 0:
        return "UNUSED"
    if period_accrued >= period_cap:
        return "USED"
    return "PARTIAL"


def _haystack(name: str, merchant_name: str | None) -> str:
    return f"{name} {merchant_name or ''}".strip()
