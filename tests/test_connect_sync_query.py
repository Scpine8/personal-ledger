import pytest


def _connect(api, auth) -> dict:
    response = api.post("/v1/items", json={}, headers=auth)
    assert response.status_code == 201, response.text
    return response.json()


def test_link_token_in_mock_mode(api, auth):
    response = api.post(
        "/v1/link/token",
        json={"client_user_id": "sean"},
        headers=auth,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["provider"] == "mock"
    assert body["link_token"].startswith("link-sandbox-mock-")


def test_connect_persists_and_query_round_trip(api, auth):
    connected = _connect(api, auth)
    item = connected["item"]
    sync = connected["sync"]

    assert item["institution_name"] == "First Platypus Bank"
    assert "access_token" not in item
    assert item["last_synced_at"]
    assert sync["accounts"] == 3
    assert sync["transactions_upserted"] == 10
    assert sync["holdings"] == 2
    assert sync["investment_transactions"] == 3

    accounts = api.get("/v1/accounts", headers=auth).json()
    assert len(accounts) == 3
    assert accounts[0]["connection_label"] == "Connected"
    assert accounts[0]["connection_action"] == "none"
    assert accounts[0]["last_synced_at"]
    types = {row["type"] for row in accounts}
    assert types == {"depository", "credit", "investment"}

    txns = api.get("/v1/transactions?limit=50", headers=auth).json()
    assert txns["total"] == 10
    grocers = api.get("/v1/transactions?q=trader", headers=auth).json()
    assert grocers["total"] == 1
    assert grocers["data"][0]["merchant_name"] == "Trader Joe's"
    assert grocers["data"][0]["flow"] == "outflow"

    payroll = api.get("/v1/transactions?q=payroll", headers=auth).json()
    assert payroll["data"][0]["flow"] == "inflow"

    pending = api.get("/v1/transactions?pending=true", headers=auth).json()
    assert pending["total"] == 1

    ranged = api.get(
        "/v1/transactions?start=2026-11-01&end=2026-11-12",
        headers=auth,
    ).json()
    assert ranged["total"] == 5

    page = api.get("/v1/transactions?limit=3&offset=0", headers=auth).json()
    assert len(page["data"]) == 3
    assert page["total"] == 10

    holdings = api.get("/v1/investments/holdings", headers=auth).json()
    tickers = {row["ticker"] for row in holdings}
    assert tickers == {"VTI", "VXUS"}
    assert pytest.approx(sum(row["institution_value"] for row in holdings), rel=1e-6) == 3700

    inv = api.get("/v1/investments/transactions", headers=auth).json()
    assert inv["total"] == 3

    summary = api.get("/v1/summary", headers=auth).json()
    assert pytest.approx(summary["cash"], rel=1e-6) == 4281.55
    assert pytest.approx(summary["liabilities"], rel=1e-6) == 612.40
    assert pytest.approx(summary["investments"], rel=1e-6) == 3700
    assert pytest.approx(summary["net_worth"], rel=1e-6) == 7369.15


def test_sync_route_returns_only_error_code_and_message(api, auth, monkeypatch):
    connected = _connect(api, auth)
    item_id = connected["item"]["id"]

    from ledger.providers.errors import ProviderError
    from ledger.providers.mock import MockProvider

    def fail_accounts(self, access_token: str):
        raise ProviderError(
            "ITEM_LOGIN_REQUIRED",
            "the login details of this item have changed",
        )

    monkeypatch.setattr(MockProvider, "get_accounts", fail_accounts)
    response = api.post(f"/v1/items/{item_id}/sync", headers=auth)
    assert response.status_code == 502
    assert response.json()["detail"] == {
        "error_code": "ITEM_LOGIN_REQUIRED",
        "error_message": "the login details of this item have changed",
    }


def test_resync_is_idempotent_for_holdings_and_transactions(api, auth):
    connected = _connect(api, auth)
    item_id = connected["item"]["id"]
    again = api.post(f"/v1/items/{item_id}/sync", headers=auth)
    assert again.status_code == 200
    txns = api.get("/v1/transactions", headers=auth).json()
    holdings = api.get("/v1/investments/holdings", headers=auth).json()
    assert txns["total"] == 10
    assert len(holdings) == 2


def test_webhook_syncs_known_item(api, auth):
    connected = _connect(api, auth)
    provider_item_id = connected["item"]["provider_item_id"]
    response = api.post(
        "/v1/webhooks/plaid",
        json={
            "webhook_type": "TRANSACTIONS",
            "webhook_code": "SYNC_UPDATES_AVAILABLE",
            "item_id": provider_item_id,
        },
        headers={"X-Webhook-Secret": "hook-secret"},
    )
    assert response.status_code == 200
    assert response.json()["synced_item_id"] == connected["item"]["id"]


def test_connection_labels_distinguish_repair_from_outage():
    from ledger.services.connection import describe_connection

    assert describe_connection("active", None) == ("Connected", "none")
    assert describe_connection("error", "ITEM_LOGIN_REQUIRED: login changed") == (
        "Needs reconnect",
        "update",
    )
    assert describe_connection("error", "USER_PERMISSION_REVOKED: revoked") == (
        "Needs a new connection",
        "connect",
    )
    assert describe_connection("error", "INSTITUTION_DOWN: try later") == (
        "Institution unavailable",
        "none",
    )


def test_item_error_webhook_marks_accounts_for_reconnect(api, auth):
    connected = _connect(api, auth)
    provider_item_id = connected["item"]["provider_item_id"]
    response = api.post(
        "/v1/webhooks/plaid",
        json={
            "webhook_type": "ITEM",
            "webhook_code": "ERROR",
            "item_id": provider_item_id,
            "error": {
                "error_code": "ITEM_LOGIN_REQUIRED",
                "error_message": "the login details of this item have changed",
            },
        },
        headers={"X-Webhook-Secret": "hook-secret"},
    )
    assert response.status_code == 200
    assert response.json()["reason"] == "connection_error"

    accounts = api.get("/v1/accounts", headers=auth).json()
    assert accounts[0]["connection_label"] == "Needs reconnect"
    assert accounts[0]["connection_action"] == "update"
    assert "ITEM_LOGIN_REQUIRED" in accounts[0]["connection_detail"]

    token = api.post(
        f"/v1/items/{connected['item']['id']}/link-token",
        json={"client_user_id": "sean"},
        headers=auth,
    )
    assert token.status_code == 200
    assert token.json()["link_token"].startswith("link-sandbox-mock-update-")

    health = api.post("/v1/items/health", headers=auth)
    assert health.status_code == 200
    assert health.json()[0]["status"] == "active"
    accounts = api.get("/v1/accounts", headers=auth).json()
    assert accounts[0]["connection_label"] == "Connected"


def test_delete_account_is_not_recreated_or_counted(api, auth):
    _connect(api, auth)
    checking = next(row for row in api.get("/v1/accounts", headers=auth).json() if row["subtype"] == "checking")
    before = api.get("/v1/transactions?limit=50", headers=auth).json()["total"]
    deleted = api.delete(f"/v1/accounts/{checking['id']}", headers=auth)
    assert deleted.status_code == 204
    subtypes = {row["subtype"] for row in api.get("/v1/accounts", headers=auth).json()}
    assert "checking" not in subtypes
    assert api.get("/v1/transactions?limit=50", headers=auth).json()["total"] < before

    synced = api.post(f"/v1/items/{checking['item_id']}/sync", headers=auth)
    assert synced.status_code == 200
    subtypes = {row["subtype"] for row in api.get("/v1/accounts", headers=auth).json()}
    assert "checking" not in subtypes
    assert api.get("/v1/summary", headers=auth).json()["cash"] == 0


def test_close_keeps_rows_and_ignores_balance(api, auth):
    from decimal import Decimal

    from sqlalchemy import func, select

    from ledger.db.engine import session_scope
    from ledger.db.models import Account, CashTransaction

    _connect(api, auth)
    checking = next(row for row in api.get("/v1/accounts", headers=auth).json() if row["subtype"] == "checking")
    with session_scope() as session:
        row = session.get(Account, checking["id"])
        row.current_balance = Decimal("1")

    closed = api.post(f"/v1/accounts/{checking['id']}/close", headers=auth)
    assert closed.status_code == 200
    assert closed.json()["status"] == "closed"

    synced = api.post(f"/v1/items/{checking['item_id']}/sync", headers=auth)
    assert synced.status_code == 200
    again = next(row for row in api.get("/v1/accounts", headers=auth).json() if row["id"] == checking["id"])
    assert again["status"] == "closed"
    assert again["current_balance"] == 1
    assert api.get("/v1/summary", headers=auth).json()["cash"] == 0
    with session_scope() as session:
        kept = session.scalar(
            select(func.count()).select_from(CashTransaction).where(CashTransaction.account_id == checking["id"])
        )
    assert kept > 0


def test_closing_the_last_account_stops_provider_sync(api, auth):
    from ledger.providers.factory import get_provider

    connected = _connect(api, auth)
    finance = get_provider()
    for row in api.get("/v1/accounts", headers=auth).json():
        response = api.post(f"/v1/accounts/{row['id']}/close", headers=auth)
        assert response.status_code == 200
    item = api.get(f"/v1/items/{connected['item']['id']}", headers=auth)
    assert item.status_code == 200
    assert item.json()["status"] == "closed"
    assert "remove_item" in finance.calls
    finance.calls.clear()
    synced = api.post(f"/v1/items/{connected['item']['id']}/sync", headers=auth)
    assert synced.status_code == 200
    assert "get_accounts" not in finance.calls


def test_net_worth_with_stock_plan_uses_vested_rsu_balance(api, auth):
    from decimal import Decimal
    from sqlalchemy import select
    from ledger.db.engine import session_scope
    from ledger.db.models import Account, Holding, Security
    from ledger.services.ids import new_id

    # Connect to populate base items
    connected = _connect(api, auth)
    item_id = connected["item"]["id"]

    # Get one existing security
    with session_scope() as session:
        security = session.scalars(select(Security).limit(1)).first()
        assert security is not None

        # Create a stock plan account
        stock_plan_account = Account(
            id=new_id(),
            item_id=item_id,
            provider="mock",
            provider_account_id="acc-stock-plan-mock",
            name="E*TRADE Stock Plan",
            type="investment",
            subtype="stock plan",
            current_balance=Decimal("25000.00"),
            available_balance=Decimal("25000.00"),
            status="open",
        )
        session.add(stock_plan_account)
        session.flush()

        # Create a holding for this stock plan account representing total potential value
        holding = Holding(
            id=new_id(),
            account_id=stock_plan_account.id,
            security_id=security.id,
            quantity=Decimal("100"),
            institution_price=Decimal("1000.00"),
            institution_value=Decimal("100000.00"), # High total potential value
            cost_basis=Decimal("80000.00"),
        )
        session.add(holding)

    # Now verify via summary endpoint
    summary = api.get("/v1/summary", headers=auth).json()

    # Normally, investments would be:
    # 3700 (base holdings) + 100000 (stock plan holdings) = 103700
    # But with our fix, investments must use stock plan account's current_balance (25000) instead:
    # 3700 + 25000 = 28700
    assert pytest.approx(summary["investments"], rel=1e-6) == 28700

    # Net worth must also be calculated using 28700 for investments
    expected_net_worth = summary["cash"] + 28700 - summary["liabilities"]
    assert pytest.approx(summary["net_worth"], rel=1e-6) == expected_net_worth

