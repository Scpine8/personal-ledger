from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import text

from ledger.db.models import Account, CashTransaction, InvestmentTransaction, Item
from ledger.services.cash_flow import (
    BillPayRow,
    CashFlowTxn,
    InvestmentCashMove,
    evaluate_cash_flow,
    load_cash_flow,
    month_window,
)
from ledger.services.ids import new_id


def _txn(
    *,
    posted_on: date,
    amount: Decimal,
    name: str,
    account_id: str = "acct-5744",
    account_label: str = "Checking (5744)",
    account_mask: str | None = "5744",
    account_type: str = "depository",
    merchant: str | None = None,
    category_primary: str | None = None,
    category_detailed: str | None = None,
    institution_name: str | None = "Bank of America",
    txn_id: str | None = None,
) -> CashFlowTxn:
    return CashFlowTxn(
        id=txn_id or new_id(),
        account_id=account_id,
        posted_on=posted_on,
        amount=amount,
        name=name,
        merchant_name=merchant,
        category_primary=category_primary,
        category_detailed=category_detailed,
        account_label=account_label,
        account_mask=account_mask,
        account_type=account_type,
        institution_name=institution_name,
    )


def _inv(
    *,
    posted_on: date,
    amount: Decimal,
    name: str = "Cash transfer",
    txn_type: str = "cash",
    subtype: str = "deposit",
) -> InvestmentCashMove:
    return InvestmentCashMove(
        id=new_id(),
        account_id="acct-brokerage",
        posted_on=posted_on,
        amount=amount,
        name=name,
        type=txn_type,
        subtype=subtype,
        account_label="Main Brokerage (6854)",
    )


def _report(**kwargs):
    defaults = dict(
        start=date(2026, 12, 1),
        end=date(2026, 12, 31),
        label="Dec 2026",
        checking=[],
        wealthfront_cash=[],
        cards=[],
        investment_moves=[],
    )
    defaults.update(kwargs)
    return evaluate_cash_flow(**defaults)


def test_month_window_defaults_to_current_month():
    start, end, label = month_window(date(2026, 12, 30))
    assert (start, end, label) == (date(2026, 12, 1), date(2026, 12, 31), "Dec 2026")
    start, end, label = month_window(date(2026, 12, 30), "2026-11")
    assert (start, end, label) == (date(2026, 11, 1), date(2026, 11, 30), "Nov 2026")


def test_payroll_counts_as_money_in_even_when_labeled_transfer():
    report = _report(
        checking=[
            _txn(
                posted_on=date(2026, 12, 5),
                amount=Decimal("-3200.00"),
                name="INTUIT PAYROLL",
                category_primary="TRANSFER_IN",
                category_detailed="TRANSFER_IN_ACCOUNT_TRANSFER",
            )
        ]
    )
    assert report.money_in == Decimal("3200.00")
    assert report.money_out == Decimal("0")
    assert report.net == Decimal("3200.00")
    assert report.excluded == ()


def test_brokerage_withdrawal_is_excluded_from_money_in():
    report = _report(
        checking=[
            _txn(
                posted_on=date(2026, 12, 8),
                amount=Decimal("-1500.00"),
                name="FIDELITY ACH",
            )
        ],
        investment_moves=[
            _inv(
                posted_on=date(2026, 12, 7),
                amount=Decimal("1500.00"),
                subtype="withdrawal",
            )
        ],
    )
    assert report.money_in == Decimal("0")
    assert report.excluded[0].reason == "transfer from investment account"


def test_brokerage_contribution_is_excluded_from_money_out():
    report = _report(
        checking=[
            _txn(
                posted_on=date(2026, 12, 10),
                amount=Decimal("2000.00"),
                name="Online Banking transfer",
            )
        ],
        investment_moves=[
            _inv(
                posted_on=date(2026, 12, 10),
                amount=Decimal("-2000.00"),
                subtype="contribution",
            )
        ],
    )
    assert report.money_out == Decimal("0")
    assert report.excluded[0].reason == "transfer to investment account"


def test_wealthfront_cash_moves_are_excluded():
    report = _report(
        checking=[
            _txn(
                posted_on=date(2026, 12, 3),
                amount=Decimal("800.00"),
                name="WEALTHFRONT TRANSFER",
            ),
            _txn(
                posted_on=date(2026, 12, 18),
                amount=Decimal("-250.00"),
                name="WEALTHFRONT TRANSFER",
            ),
        ],
        wealthfront_cash=[
            _txn(
                posted_on=date(2026, 12, 3),
                amount=Decimal("-800.00"),
                name="Transfer from Bank of America",
                account_id="acct-wf",
                account_label="Individual Cash Account (2546)",
                account_mask="2546",
                institution_name="Wealthfront",
            ),
            _txn(
                posted_on=date(2026, 12, 18),
                amount=Decimal("250.00"),
                name="Transfer to Bank of America",
                account_id="acct-wf",
                account_label="Individual Cash Account (2546)",
                account_mask="2546",
                institution_name="Wealthfront",
            ),
        ],
    )
    assert report.money_in == Decimal("0")
    assert report.money_out == Decimal("0")
    assert {row.reason for row in report.excluded} == {
        "transfer to Wealthfront Cash",
        "transfer from Wealthfront Cash",
    }


def test_card_purchase_counts_and_payment_does_not():
    report = _report(
        checking=[
            _txn(
                posted_on=date(2026, 12, 12),
                amount=Decimal("86.44"),
                name="Trader Joe's",
            ),
            _txn(
                posted_on=date(2026, 12, 20),
                amount=Decimal("612.40"),
                name="AMERICAN EXPRESS ACH PMT",
                category_primary="LOAN_PAYMENTS",
                category_detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT",
            ),
        ],
        cards=[
            _txn(
                posted_on=date(2026, 12, 11),
                amount=Decimal("42.19"),
                name="Amazon",
                account_id="acct-card",
                account_label="Platinum Card (1009)",
                account_mask="1009",
                account_type="credit",
                institution_name="American Express",
            ),
            _txn(
                posted_on=date(2026, 12, 20),
                amount=Decimal("-612.40"),
                name="ONLINE PAYMENT THANK YOU",
                account_id="acct-card",
                account_label="Platinum Card (1009)",
                account_mask="1009",
                account_type="credit",
                institution_name="American Express",
            ),
        ],
    )
    assert report.money_in == Decimal("0")
    assert report.money_out == Decimal("128.63")
    assert report.net == Decimal("-128.63")
    assert all("payment" in row.reason for row in report.excluded)


def test_card_refund_reduces_money_out():
    report = _report(
        cards=[
            _txn(
                posted_on=date(2026, 12, 4),
                amount=Decimal("64.80"),
                name="CHEZ PANISSE",
                account_id="acct-card",
                account_label="Gold Card (2009)",
                account_mask="2009",
                account_type="credit",
            ),
            _txn(
                posted_on=date(2026, 12, 6),
                amount=Decimal("-14.80"),
                name="CHEZ PANISSE REFUND",
                account_id="acct-card",
                account_label="Gold Card (2009)",
                account_mask="2009",
                account_type="credit",
            ),
        ]
    )
    assert report.money_out == Decimal("50.00")


def test_investment_name_fallback_excludes_unpaired_checking_transfer():
    report = _report(
        checking=[
            _txn(
                posted_on=date(2026, 12, 15),
                amount=Decimal("500.00"),
                name="SCHWAB BROKERAGE",
            )
        ]
    )
    assert report.money_out == Decimal("0")
    assert report.excluded[0].reason == "transfer to investment account"


def test_bilt_billpay_rows_are_reported_and_not_counted():
    report = _report(
        checking=[
            _txn(
                posted_on=date(2026, 12, 1),
                amount=Decimal("-100.00"),
                name="Payroll",
            )
        ],
        bilt_billpay=[
            BillPayRow(
                posted_on=date(2026, 12, 2),
                description="Rent",
                amount=Decimal("2100.00"),
            )
        ],
    )
    assert report.money_in == Decimal("100.00")
    assert report.money_out == Decimal("0")
    assert report.bilt_billpay[0].description == "Rent"


def _seed_item(db, *, item_id: str, institution: str, token: str) -> Item:
    now = datetime.now(UTC)
    item = Item(
        id=item_id,
        provider="mock",
        provider_item_id=f"provider-{item_id}",
        access_token=token,
        institution_name=institution,
        status="active",
        created_at=now,
        updated_at=now,
    )
    db.add(item)
    return item


def _seed_account(
    db,
    *,
    account_id: str,
    item_id: str,
    name: str,
    mask: str,
    account_type: str,
    subtype: str,
) -> Account:
    now = datetime.now(UTC)
    account = Account(
        id=account_id,
        item_id=item_id,
        provider="mock",
        provider_account_id=f"provider-{account_id}",
        name=name,
        mask=mask,
        type=account_type,
        subtype=subtype,
        iso_currency_code="USD",
        status="open",
        created_at=now,
        updated_at=now,
    )
    db.add(account)
    return account


def _seed_cash(db, *, account_id: str, posted_on: date, amount: Decimal, name: str) -> None:
    now = datetime.now(UTC)
    db.add(
        CashTransaction(
            id=new_id(),
            account_id=account_id,
            provider="mock",
            provider_transaction_id=new_id(),
            posted_on=posted_on,
            amount=amount,
            iso_currency_code="USD",
            name=name,
            pending=False,
            created_at=now,
            updated_at=now,
        )
    )


def test_load_cash_flow_from_database(api):
    from ledger.db.engine import session_scope

    with session_scope() as db:
        _seed_item(db, item_id="item-bofa", institution="Bank of America", token="tok-bofa")
        _seed_item(db, item_id="item-amex", institution="American Express", token="tok-amex")
        _seed_item(db, item_id="item-fid", institution="Fidelity", token="tok-fid")
        _seed_item(db, item_id="item-wf", institution="Wealthfront", token="tok-wf")
        _seed_item(db, item_id="item-bilt", institution="Bilt Rewards", token="tok-bilt")
        _seed_account(
            db,
            account_id="acct-5744",
            item_id="item-bofa",
            name="Checking",
            mask="5744",
            account_type="depository",
            subtype="checking",
        )
        _seed_account(
            db,
            account_id="acct-card",
            item_id="item-amex",
            name="Platinum Card",
            mask="1009",
            account_type="credit",
            subtype="credit card",
        )
        _seed_account(
            db,
            account_id="acct-brokerage",
            item_id="item-fid",
            name="Main Brokerage",
            mask="6854",
            account_type="investment",
            subtype="brokerage",
        )
        _seed_account(
            db,
            account_id="acct-wf",
            item_id="item-wf",
            name="Individual Cash Account",
            mask="2546",
            account_type="depository",
            subtype="checking",
        )
        _seed_account(
            db,
            account_id="acct-billpay",
            item_id="item-bilt",
            name="BillPay Account",
            mask="9604",
            account_type="depository",
            subtype="limited purpose checking",
        )
        db.flush()
        _seed_cash(
            db,
            account_id="acct-5744",
            posted_on=date(2026, 12, 5),
            amount=Decimal("-3200.00"),
            name="INTUIT PAYROLL",
        )
        _seed_cash(
            db,
            account_id="acct-5744",
            posted_on=date(2026, 12, 9),
            amount=Decimal("40.00"),
            name="Trader Joe's",
        )
        _seed_cash(
            db,
            account_id="acct-card",
            posted_on=date(2026, 12, 11),
            amount=Decimal("18.90"),
            name="Uber",
        )
        _seed_cash(
            db,
            account_id="acct-5744",
            posted_on=date(2026, 12, 14),
            amount=Decimal("-750.00"),
            name="FIDELITY ACH",
        )
        now = datetime.now(UTC)
        db.add(
            InvestmentTransaction(
                id=new_id(),
                account_id="acct-brokerage",
                provider="mock",
                provider_investment_transaction_id=new_id(),
                posted_on=date(2026, 12, 13),
                name="Withdrawal",
                amount=Decimal("750.00"),
                type="cash",
                subtype="withdrawal",
                iso_currency_code="USD",
                created_at=now,
                updated_at=now,
            )
        )
        _seed_cash(
            db,
            account_id="acct-billpay",
            posted_on=date(2026, 12, 2),
            amount=Decimal("2100.00"),
            name="Rent",
        )

    with session_scope() as db:
        report = load_cash_flow(db, today=date(2026, 12, 30))

    assert report.money_in == Decimal("3200.00")
    assert report.money_out == Decimal("58.90")
    assert report.net == Decimal("3141.10")
    assert report.bilt_billpay[0].description == "Rent"


def test_script_refuses_when_locked(api, monkeypatch):
    monkeypatch.delenv("CODE", raising=False)
    from scripts import cash_flow as cash_flow_script

    assert cash_flow_script.main([]) == 1


def test_script_prints_totals(api, auth, monkeypatch, capsys):
    from ledger.db.engine import session_scope

    with session_scope() as db:
        _seed_item(db, item_id="item-bofa", institution="Bank of America", token="tok-bofa")
        _seed_account(
            db,
            account_id="acct-5744",
            item_id="item-bofa",
            name="Checking",
            mask="5744",
            account_type="depository",
            subtype="checking",
        )
        db.flush()
        _seed_cash(
            db,
            account_id="acct-5744",
            posted_on=date(2026, 12, 5),
            amount=Decimal("-100.00"),
            name="Payroll",
        )
        _seed_cash(
            db,
            account_id="acct-5744",
            posted_on=date(2026, 12, 6),
            amount=Decimal("25.00"),
            name="Coffee",
        )

    monkeypatch.delenv("CODE", raising=False)
    from scripts import cash_flow as cash_flow_script

    assert cash_flow_script.main(["--month", "2026-12"]) == 0
    out = capsys.readouterr().out
    assert "Cash flow for Dec 2026" in out
    assert "100.00" in out
    assert "25.00" in out
    assert "75.00" in out


def test_script_wrong_code_fails(api, monkeypatch):
    from ledger.db.engine import get_owner_engine

    with get_owner_engine().begin() as connection:
        connection.execute(text("UPDATE totp_factor SET last_accepted_step = NULL"))
        connection.execute(text("DELETE FROM sessions"))

    monkeypatch.setenv("CODE", "000000")
    from scripts import cash_flow as cash_flow_script

    assert cash_flow_script.main([]) == 1
