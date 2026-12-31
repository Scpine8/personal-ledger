import threading
from datetime import UTC, datetime

import pyotp
from sqlalchemy import text

from tests.totp_setup import TEST_TOTP_SECRET


def test_sync_script_refuses_when_locked(api, monkeypatch):
    monkeypatch.delenv("CODE", raising=False)
    from scripts import sync as sync_script

    assert sync_script.main() == 1


def test_sync_script_handles_no_items(api, monkeypatch, capsys):
    from ledger.db.engine import session_scope
    from ledger.services.auth import issue_session
    from scripts import sync as sync_script

    with session_scope() as db:
        issue_session(db)
    monkeypatch.delenv("CODE", raising=False)

    assert sync_script.main() == 0
    assert "No open accounts to sync." in capsys.readouterr().out


def test_sync_script_runs_with_code(api, auth, monkeypatch, capsys):
    connected = api.post("/v1/items", headers=auth, json={}).json()
    item_id = connected["item"]["id"]

    from ledger.db.engine import get_owner_engine

    with get_owner_engine().begin() as connection:
        connection.execute(text("UPDATE totp_factor SET last_accepted_step = NULL"))
        connection.execute(text("DELETE FROM sessions"))

    monkeypatch.setenv("CODE", pyotp.TOTP(TEST_TOTP_SECRET).now())
    from scripts import sync as sync_script

    assert sync_script.main() == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0].startswith("Syncing 1 institution (3 accounts):")
    assert "Plaid Checking (0000)" in out
    assert "\u2713 First Platypus Bank finished syncing (3 accounts," in out
    assert lines[-1] == "All accounts synced."

    with get_owner_engine().begin() as connection:
        connection.execute(text("UPDATE totp_factor SET last_accepted_step = NULL"))
    session_resp = api.post(
        "/v1/session",
        json={"code": pyotp.TOTP(TEST_TOTP_SECRET).now()},
    )
    fresh_auth = {"X-API-Key": session_resp.json()["api_key"]}
    item_resp = api.get(f"/v1/items/{item_id}", headers=fresh_auth)
    assert item_resp.status_code == 200
    assert item_resp.json()["status"] == "active"
    assert item_resp.json()["last_synced_at"] is not None


def test_sync_script_reuses_live_unlock(api, auth, monkeypatch, capsys):
    api.post("/v1/items", headers=auth, json={})
    monkeypatch.delenv("CODE", raising=False)
    from scripts import sync as sync_script

    assert sync_script.main() == 0
    out = capsys.readouterr().out
    assert "\u2713 First Platypus Bank finished syncing" in out
    assert out.splitlines()[-1] == "All accounts synced."


def test_sync_wrong_code_fails(api, monkeypatch):
    from ledger.db.engine import get_owner_engine

    with get_owner_engine().begin() as connection:
        connection.execute(text("UPDATE totp_factor SET last_accepted_step = NULL"))

    totp = pyotp.TOTP(TEST_TOTP_SECRET)
    current = int(__import__("time").time()) // 30
    blocked = {totp.generate_otp(current + offset) for offset in (-1, 0, 1)}
    code = next(c for c in ("000000", "111111", "222222") if c not in blocked)
    monkeypatch.setenv("CODE", code)
    from scripts import sync as sync_script

    assert sync_script.main() == 1


def test_sync_script_skips_closed_items(api, auth, monkeypatch, capsys):
    connected = api.post("/v1/items", headers=auth, json={}).json()
    item_id = connected["item"]["id"]
    accounts = api.get("/v1/accounts", headers=auth).json()
    for account in accounts:
        if account["item_id"] == item_id:
            resp = api.post(f"/v1/accounts/{account['id']}/close", headers=auth)
            assert resp.status_code == 200

    monkeypatch.delenv("CODE", raising=False)
    from scripts import sync as sync_script

    assert sync_script.main() == 0
    assert "No open accounts to sync." in capsys.readouterr().out


def test_sync_script_runs_items_in_parallel(api, auth, monkeypatch, capsys):
    api.post("/v1/items", headers=auth, json={})

    from ledger.db.engine import session_scope
    from ledger.db.models import Item
    from ledger.providers.mock import MockProvider
    from scripts import sync as sync_script

    with session_scope() as db:
        db.add(
            Item(
                id="item-parallel-2",
                provider="mock",
                provider_item_id="mock-item-parallel-2",
                access_token="access-sandbox-mock-parallel2",
                institution_name="Second Bank",
                status="active",
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        )

    barrier = threading.Barrier(2, timeout=3.0)

    class ParallelCheckProvider(MockProvider):
        def get_accounts(self, access_token: str):
            barrier.wait()
            return super().get_accounts(access_token)

    monkeypatch.setattr(sync_script, "get_provider", lambda: ParallelCheckProvider())
    monkeypatch.delenv("CODE", raising=False)

    assert sync_script.main() == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0].startswith("Syncing 2 institutions (3 accounts):")
    assert "  - First Platypus Bank: Plaid Brokerage (5555), Plaid Checking (0000), Plaid Credit Card (3333)" in lines
    assert "  - Second Bank" in lines
    assert any(line.startswith("\u2713 First Platypus Bank finished syncing") for line in lines)
    assert any(line.startswith("\u2713 Second Bank finished syncing") for line in lines)
    assert lines[-1] == "All accounts synced."


def test_sync_script_surfaces_plaid_error_code_and_message_after_all_finish(
    api, auth, monkeypatch, capsys
):
    api.post("/v1/items", headers=auth, json={})

    from ledger.db.engine import session_scope
    from ledger.db.models import Item
    from ledger.providers.mock import MockProvider
    from scripts import sync as sync_script

    with session_scope() as db:
        db.add(
            Item(
                id="item-login-required",
                provider="mock",
                provider_item_id="mock-item-login",
                access_token="access-login",
                institution_name="E*TRADE from Morgan Stanley",
                status="active",
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        )

    class LoginRequiredError(Exception):
        def __init__(self) -> None:
            self.body = (
                '{"error_type":"ITEM_ERROR","error_code":"ITEM_LOGIN_REQUIRED",'
                '"error_message":"the login details of this item have changed",'
                '"request_id":"req-should-not-print"}'
            )
            super().__init__(
                "(400) Reason: Bad Request HTTP response headers: secret-header "
                f"HTTP response body: {self.body}"
            )

    class PartialFailProvider(MockProvider):
        def get_accounts(self, access_token: str):
            if access_token == "access-login":
                raise LoginRequiredError()
            return super().get_accounts(access_token)

    monkeypatch.setattr(sync_script, "get_provider", lambda: PartialFailProvider())
    monkeypatch.delenv("CODE", raising=False)

    assert sync_script.main() == 1
    captured = capsys.readouterr()
    assert "\u2713 First Platypus Bank finished syncing (3 accounts," in captured.out
    assert "ITEM_LOGIN_REQUIRED" not in captured.out
    assert captured.err.splitlines()[0] == "Sync errors:"
    assert "\u2715 E*TRADE from Morgan Stanley" in captured.err
    assert "error_code: ITEM_LOGIN_REQUIRED" in captured.err
    assert "error_message: the login details of this item have changed" in captured.err
    assert "req-should-not-print" not in captured.err
    assert "HTTP response" not in captured.err
    assert "secret-header" not in captured.err


def test_sync_script_continues_on_item_error_and_redacts_urls(api, auth, monkeypatch, capsys):
    first = api.post("/v1/items", headers=auth, json={}).json()["item"]

    from ledger.db.engine import session_scope
    from ledger.db.models import Item
    from ledger.providers.mock import MockProvider
    from scripts import sync as sync_script

    with session_scope() as db:
        db.add(
            Item(
                id="item-fail-test",
                provider="mock",
                provider_item_id="mock-item-fail",
                access_token="access-fail",
                institution_name="Failing Bank",
                status="active",
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        )

    class PartialFailProvider(MockProvider):
        def get_accounts(self, access_token: str):
            if access_token == "access-fail":
                raise RuntimeError("boom at postgresql://user:secret@host/db")
            return super().get_accounts(access_token)

    monkeypatch.setattr(sync_script, "get_provider", lambda: PartialFailProvider())
    monkeypatch.delenv("CODE", raising=False)

    assert sync_script.main() == 1
    captured = capsys.readouterr()
    assert "Syncing 2 institutions (3 accounts):" in captured.out
    assert "\u2713 First Platypus Bank finished syncing (3 accounts," in captured.out
    assert "failed to sync" not in captured.out
    assert captured.err.splitlines()[0] == "Sync errors:"
    assert "\u2715 Failing Bank" in captured.err
    assert "error_message: boom at postgresql://…" in captured.err
    assert "user:secret" not in captured.err

    items = {item["id"]: item for item in api.get("/v1/items", headers=auth).json()}
    assert items[first["id"]]["status"] == "active"
    assert items["item-fail-test"]["status"] == "error"
    assert "user:secret" not in (items["item-fail-test"]["error"] or "")
