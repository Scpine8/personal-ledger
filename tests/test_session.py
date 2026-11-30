import time
from datetime import timedelta

import pyotp
import pytest
from sqlalchemy import text

from ledger.config import get_settings
from ledger.db.engine import get_owner_engine, get_reader_engine, session_scope
from ledger.services.auth import enroll_totp, issue_session
from ledger.services.db_lock import reader_database_url
from tests.totp_setup import TEST_TOTP_SECRET


def _reset_step() -> None:
    with get_owner_engine().begin() as connection:
        connection.execute(text("UPDATE totp_factor SET last_accepted_step = NULL"))


def test_query_requires_a_session(api):
    response = api.get("/v1/accounts", headers={"X-API-Key": "dev-local-key"})
    assert response.status_code == 401


def test_query_requires_api_key_header(api):
    assert api.get("/v1/accounts").status_code == 401


def test_wrong_code_is_rejected(api):
    _reset_step()
    totp = pyotp.TOTP(TEST_TOTP_SECRET)
    current = int(time.time()) // 30
    blocked = {totp.generate_otp(current + offset) for offset in (-1, 0, 1)}
    code = next(candidate for candidate in ("000000", "111111", "222222") if candidate not in blocked)
    response = api.post("/v1/session", json={"code": code})
    assert response.status_code == 401


def test_non_digit_code_is_rejected(api):
    assert api.post("/v1/session", json={"code": "abcdef"}).status_code == 422
    assert api.post("/v1/session", json={"code": "12345"}).status_code == 422
    assert api.post("/v1/session", json={"code": "1234567"}).status_code == 422


def test_previous_totp_window_is_accepted(api):
    _reset_step()
    totp = pyotp.TOTP(TEST_TOTP_SECRET)
    prior = totp.generate_otp(int(time.time()) // 30 - 1)
    opened = api.post("/v1/session", json={"code": prior})
    assert opened.status_code == 200
    assert api.get("/v1/accounts", headers={"X-API-Key": opened.json()["api_key"]}).status_code == 200


def test_code_opens_a_query(api):
    _reset_step()
    opened = api.post("/v1/session", json={"code": pyotp.TOTP(TEST_TOTP_SECRET).now()})
    assert opened.status_code == 200
    body = opened.json()
    assert body["api_key"]
    assert body["expires_at"]
    accounts = api.get("/v1/accounts", headers={"X-API-Key": body["api_key"]})
    assert accounts.status_code == 200
    assert get_reader_engine() is not None


def test_reused_code_is_rejected(api):
    _reset_step()
    code = pyotp.TOTP(TEST_TOTP_SECRET).now()
    assert api.post("/v1/session", json={"code": code}).status_code == 200
    again = api.post("/v1/session", json={"code": code})
    assert again.status_code == 401


def test_second_unlock_keeps_prior_token_working(api):
    with session_scope() as db:
        first, _ = issue_session(db)
    with session_scope() as db:
        second, _ = issue_session(db)
    assert api.get("/v1/accounts", headers={"X-API-Key": first}).status_code == 200
    assert api.get("/v1/accounts", headers={"X-API-Key": second}).status_code == 200


def test_expired_session_cannot_query(api):
    with session_scope() as db:
        token, _expires = issue_session(db, ttl=timedelta(seconds=-5))
    response = api.get("/v1/accounts", headers={"X-API-Key": token})
    assert response.status_code == 401


def test_missing_factor_key(api, monkeypatch):
    monkeypatch.setenv("LEDGER_FACTOR_KEY", "")
    get_settings.cache_clear()
    response = api.post("/v1/session", json={"code": "123456"})
    assert response.status_code == 503


def test_session_without_enrollment(api):
    with get_owner_engine().begin() as connection:
        connection.execute(text("TRUNCATE TABLE totp_factor"))
    response = api.post("/v1/session", json={"code": "123456"})
    assert response.status_code == 503
    assert "enrolled" in response.json()["detail"].lower()


def test_double_enroll_is_rejected(api):
    with session_scope() as db:
        with pytest.raises(RuntimeError, match="already enrolled"):
            enroll_totp(db, secret=TEST_TOTP_SECRET)


def test_reader_url_uses_ledger_reader(api):
    url = reader_database_url("temporary-secret")
    assert "ledger_reader:" in url
    assert "temporary-secret" in url


def test_webhook_is_skipped_while_locked(api):
    response = api.post(
        "/v1/webhooks/plaid",
        json={
            "webhook_type": "TRANSACTIONS",
            "webhook_code": "SYNC_UPDATES_AVAILABLE",
            "item_id": "item-does-not-matter",
        },
        headers={"X-Webhook-Secret": "hook-secret"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["accepted"] is True
    assert body["reason"] == "locked"
    assert body["synced_item_id"] is None
