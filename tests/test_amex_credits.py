from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import text

from ledger.db.models import Account, CashTransaction, Item
from ledger.services.amex_credits import (
    GOLD_BENEFITS,
    PLATINUM_BENEFITS,
    AccountInfo,
    CardProduct,
    CreditRow,
    classify_card,
    evaluate_credits,
    is_card_payment,
    match_benefit,
    period_window,
)


def _row(
    *,
    posted_on: date,
    amount: Decimal,
    name: str,
    merchant: str | None = None,
    pending: bool = False,
    account_id: str = "acct-plat",
    account_label: str = "Platinum Card (1008)",
    product: CardProduct = "platinum",
) -> CreditRow:
    return CreditRow(
        posted_on=posted_on,
        name=name,
        merchant_name=merchant,
        amount=amount,
        pending=pending,
        account_id=account_id,
        account_label=account_label,
        product=product,
    )


def test_period_windows():
    as_of = date(2026, 12, 9)
    start, end, label = period_window(2026, as_of, "monthly")
    assert (start, end, label) == (date(2026, 12, 1), date(2026, 12, 31), "Dec 2026")
    start, end, label = period_window(2026, as_of, "quarterly")
    assert (start, end, label) == (date(2026, 10, 1), date(2026, 12, 31), "Q4 2026")
    start, end, label = period_window(2026, as_of, "semiannual")
    assert (start, end, label) == (date(2026, 7, 1), date(2026, 12, 31), "H2 2026")
    start, end, label = period_window(2026, as_of, "annual")
    assert (start, end, label) == (date(2026, 1, 1), date(2026, 12, 31), "2026")


def test_classify_card_distinguishes_gold_and_platinum():
    assert classify_card("Platinum Card") == "platinum"
    assert classify_card("The Platinum Card", "American Express Platinum") == "platinum"
    assert classify_card("Gold Card") == "gold"
    assert classify_card("The Gold Card", "American Express Gold Card") == "gold"
    assert classify_card("Blue Cash Everyday") == "other"


def test_match_benefit_catalogs_are_product_specific():
    assert match_benefit("RESY CREDIT", "Resy", PLATINUM_BENEFITS).key == "resy"
    assert match_benefit("RESY CREDIT", "Resy", GOLD_BENEFITS).key == "resy"
    assert match_benefit("HULU CREDIT", "Hulu", PLATINUM_BENEFITS).key == "digital_entertainment"
    assert match_benefit("HULU CREDIT", "Hulu", GOLD_BENEFITS) is None
    assert match_benefit("FIVE GUYS CREDIT", "Five Guys", GOLD_BENEFITS).key == "dining"
    assert match_benefit("FIVE GUYS CREDIT", "Five Guys", PLATINUM_BENEFITS) is None
    assert match_benefit("DUNKIN CREDIT", "Dunkin'", GOLD_BENEFITS).key == "dunkin"
    assert is_card_payment("ONLINE PAYMENT - THANK YOU", None)
    assert not is_card_payment("RESY CREDIT", "Resy")


def test_evaluate_credits_keeps_gold_and_platinum_caps_separate():
    rows = [
        _row(posted_on=date(2026, 10, 4), amount=Decimal("-100.00"), name="RESY CREDIT", merchant="Resy"),
        _row(posted_on=date(2026, 12, 2), amount=Decimal("-25.00"), name="HULU CREDIT", merchant="Hulu"),
        _row(posted_on=date(2026, 11, 1), amount=Decimal("-15.49"), name="NETFLIX.COM", merchant="Netflix"),
        _row(posted_on=date(2026, 6, 1), amount=Decimal("-50.00"), name="RESY CREDIT", merchant="Resy"),
        _row(
            posted_on=date(2026, 11, 20),
            amount=Decimal("-50.00"),
            name="RESY CREDIT",
            merchant="Resy",
            account_id="acct-gold",
            account_label="Gold Card (2002)",
            product="gold",
        ),
        _row(
            posted_on=date(2026, 12, 3),
            amount=Decimal("-10.00"),
            name="FIVE GUYS",
            merchant="Five Guys",
            account_id="acct-gold",
            account_label="Gold Card (2002)",
            product="gold",
        ),
        _row(
            posted_on=date(2026, 12, 4),
            amount=Decimal("-7.00"),
            name="DUNKIN",
            merchant="Dunkin'",
            account_id="acct-gold",
            account_label="Gold Card (2002)",
            product="gold",
        ),
        _row(posted_on=date(2026, 12, 8), amount=Decimal("-612.40"), name="ONLINE PAYMENT THANK YOU"),
    ]
    report = evaluate_credits(
        rows,
        year=2026,
        today=date(2026, 12, 9),
        accounts=[
            AccountInfo("acct-plat", "Platinum Card (1008)", "platinum"),
            AccountInfo("acct-gold", "Gold Card (2002)", "gold"),
        ],
    )
    by_label = {account.account_label: account for account in report.accounts}
    platinum = {usage.benefit.key: usage for usage in by_label["Platinum Card (1008)"].benefits}
    gold = {usage.benefit.key: usage for usage in by_label["Gold Card (2002)"].benefits}

    assert platinum["resy"].benefit.annual_cap == Decimal("400")
    assert platinum["resy"].period_label == "Q4 2026"
    assert platinum["resy"].period_accrued == Decimal("100.00")
    assert platinum["resy"].ytd_accrued == Decimal("150.00")
    assert platinum["digital_entertainment"].status == "USED"
    assert platinum["digital_entertainment"].ytd_accrued == Decimal("25.00")
    assert by_label["Platinum Card (1008)"].unmatched[0].description == "Netflix"

    assert gold["resy"].benefit.annual_cap == Decimal("100")
    assert gold["resy"].period_label == "H2 2026"
    assert gold["resy"].status == "USED"
    assert gold["resy"].period_accrued == Decimal("50.00")
    assert gold["dining"].status == "USED"
    assert gold["dining"].period_accrued == Decimal("10.00")
    assert gold["dunkin"].status == "USED"
    assert gold["dunkin"].period_accrued == Decimal("7.00")
    assert gold["dining"].ytd_accrued == Decimal("10.00")
    assert not any(usage.benefit.key == "digital_entertainment" for usage in by_label["Gold Card (2002)"].benefits)
    assert any("Gold Uber Cash" in note for note in by_label["Gold Card (2002)"].notes)
    assert any("Platinum Uber Cash" in note for note in by_label["Platinum Card (1008)"].notes)


def test_script_refuses_when_locked(api, monkeypatch):
    monkeypatch.delenv("CODE", raising=False)
    from scripts import amex_credits as amex_script

    assert amex_script.main(["--no-sync"]) == 1


def test_script_handles_no_amex_item(api, auth, monkeypatch, capsys):
    api.post("/v1/items", headers=auth, json={})
    monkeypatch.delenv("CODE", raising=False)
    from scripts import amex_credits as amex_script

    assert amex_script.main(["--no-sync", "--year", "2026"]) == 0
    assert "No linked American Express institution." in capsys.readouterr().out


def _seed_amex(db, *, include_other: bool = False, include_gold: bool = False) -> str:
    now = datetime.now(UTC)
    item = Item(
        id="item-amex",
        provider="mock",
        provider_item_id="mock-item-amex",
        access_token="access-sandbox-mock-amex",
        institution_name="American Express",
        status="active",
        created_at=now,
        updated_at=now,
    )
    platinum = Account(
        id="acct-amex",
        item_id=item.id,
        provider="mock",
        provider_account_id="acc-amex-plat",
        name="Platinum Card",
        mask="1008",
        type="credit",
        subtype="credit card",
        iso_currency_code="USD",
        current_balance=Decimal("200.00"),
        status="open",
        created_at=now,
        updated_at=now,
    )
    db.add(item)
    db.add(platinum)
    db.add(
        CashTransaction(
            id="tx-resy",
            account_id=platinum.id,
            provider="mock",
            provider_transaction_id="tx-resy",
            posted_on=date(2026, 11, 12),
            amount=Decimal("-87.40"),
            iso_currency_code="USD",
            name="RESY CREDIT",
            merchant_name="Resy",
            pending=False,
        )
    )
    db.add(
        CashTransaction(
            id="tx-hulu",
            account_id=platinum.id,
            provider="mock",
            provider_transaction_id="tx-hulu",
            posted_on=date(2026, 12, 1),
            amount=Decimal("-18.99"),
            iso_currency_code="USD",
            name="HULU",
            merchant_name="Hulu",
            pending=False,
        )
    )
    if include_gold:
        gold = Account(
            id="acct-gold",
            item_id=item.id,
            provider="mock",
            provider_account_id="acc-amex-gold",
            name="Gold Card",
            official_name="American Express Gold Card",
            mask="2002",
            type="credit",
            subtype="credit card",
            iso_currency_code="USD",
            current_balance=Decimal("80.00"),
            status="open",
            created_at=now,
            updated_at=now,
        )
        db.add(gold)
        db.add(
            CashTransaction(
                id="tx-gold-resy",
                account_id=gold.id,
                provider="mock",
                provider_transaction_id="tx-gold-resy",
                posted_on=date(2026, 8, 9),
                amount=Decimal("-50.00"),
                iso_currency_code="USD",
                name="RESY CREDIT",
                merchant_name="Resy",
                pending=False,
            )
        )
        db.add(
            CashTransaction(
                id="tx-gold-dining",
                account_id=gold.id,
                provider="mock",
                provider_transaction_id="tx-gold-dining",
                posted_on=date(2026, 12, 2),
                amount=Decimal("-10.00"),
                iso_currency_code="USD",
                name="GRUBHUB CREDIT",
                merchant_name="Grubhub",
                pending=False,
            )
        )
    if include_other:
        other = Item(
            id="item-other",
            provider="mock",
            provider_item_id="mock-item-other",
            access_token="access-sandbox-mock-other",
            institution_name="First Platypus Bank",
            status="active",
            created_at=now,
            updated_at=now,
        )
        db.add(other)
    return item.id


def test_script_reports_seeded_credits_without_sync(api, auth, monkeypatch, capsys):
    from ledger.db.engine import session_scope

    with session_scope() as db:
        _seed_amex(db)

    monkeypatch.delenv("CODE", raising=False)
    from scripts import amex_credits as amex_script

    assert amex_script.main(["--no-sync", "--year", "2026"]) == 0
    out = capsys.readouterr().out
    assert "Amex Gold and Platinum credits for 2026" in out
    assert "Platinum: Platinum Card (1008)" in out
    assert "No Gold Card linked." in out
    assert "Resy" in out
    assert "Digital Entertainment" in out
    assert "PARTIAL" in out
    assert "Matched credits:" in out


def test_script_reports_gold_and_platinum_separately(api, auth, monkeypatch, capsys):
    from ledger.db.engine import session_scope

    with session_scope() as db:
        _seed_amex(db, include_gold=True)

    monkeypatch.delenv("CODE", raising=False)
    from scripts import amex_credits as amex_script

    assert amex_script.main(["--no-sync", "--year", "2026"]) == 0
    out = capsys.readouterr().out
    assert "Platinum: Platinum Card (1008)" in out
    assert "Gold: Gold Card (2002)" in out
    assert "No Gold Card linked." not in out
    assert "Dining" in out
    assert "Dunkin'" in out
    assert "$50.00 / $50.00 (H2 2026)" in out
    assert "$87.40 / $100.00 (Q4 2026)" in out
    platinum_block, gold_block = out.split("Gold: Gold Card (2002)", 1)
    assert "Digital Entertainment" in platinum_block
    assert "Digital Entertainment" not in gold_block
    assert "Dining" in gold_block
    assert "Dining" not in platinum_block


def test_script_syncs_only_amex_items(api, auth, monkeypatch, capsys):
    from ledger.db.engine import session_scope
    from ledger.db.models import Item as ItemModel
    from ledger.providers.mock import MockProvider
    from scripts import amex_credits as amex_script

    with session_scope() as db:
        _seed_amex(db, include_other=True)

    synced: list[str] = []

    class TrackingProvider(MockProvider):
        def get_accounts(self, access_token: str):
            synced.append(access_token)
            return super().get_accounts(access_token)

    monkeypatch.setattr(amex_script, "get_provider", lambda: TrackingProvider())
    monkeypatch.delenv("CODE", raising=False)

    assert amex_script.main(["--year", "2026"]) == 0
    assert synced == ["access-sandbox-mock-amex"]
    out = capsys.readouterr().out
    assert "Syncing American Express" in out
    assert "American Express finished syncing" in out

    with session_scope() as db:
        other = db.get(ItemModel, "item-other")
        assert other is not None
        assert other.last_synced_at is None


def test_script_wrong_code_fails(api, monkeypatch):
    from ledger.db.engine import get_owner_engine

    with get_owner_engine().begin() as connection:
        connection.execute(text("UPDATE totp_factor SET last_accepted_step = NULL"))
        connection.execute(text("DELETE FROM sessions"))

    monkeypatch.setenv("CODE", "000000")
    from scripts import amex_credits as amex_script

    assert amex_script.main(["--no-sync"]) == 1
