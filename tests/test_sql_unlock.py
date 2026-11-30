import pyotp
import pytest

from tests.totp_setup import TEST_TOTP_SECRET


def test_sql_script_refuses_when_locked(api, monkeypatch):
    monkeypatch.delenv("CODE", raising=False)
    from scripts import sql as sql_script

    monkeypatch.setattr(sql_script.sys, "argv", ["sql.py", "SELECT 1 AS n"])
    assert sql_script.main() == 1


def test_sql_script_runs_with_code(api, monkeypatch, capsys):
    from ledger.db.engine import get_owner_engine
    from sqlalchemy import text

    with get_owner_engine().begin() as connection:
        connection.execute(text("UPDATE totp_factor SET last_accepted_step = NULL"))

    monkeypatch.setenv("CODE", pyotp.TOTP(TEST_TOTP_SECRET).now())
    from scripts import sql as sql_script

    monkeypatch.setattr(sql_script.sys, "argv", ["sql.py", "SELECT 1 AS n"])
    assert sql_script.main() == 0
    captured = capsys.readouterr()
    assert "n" in captured.out
    assert "1" in captured.out


def test_sql_script_reuses_live_unlock(api, monkeypatch, capsys):
    from ledger.db.engine import session_scope
    from ledger.services.auth import issue_session
    from scripts import sql as sql_script

    with session_scope() as db:
        issue_session(db)
    monkeypatch.delenv("CODE", raising=False)
    monkeypatch.setattr(sql_script.sys, "argv", ["sql.py", "SELECT 2 AS n"])
    assert sql_script.main() == 0
    assert "2" in capsys.readouterr().out


def test_sql_script_rejects_writes(api, monkeypatch):
    from scripts import sql as sql_script

    with pytest.raises(SystemExit, match="only SELECT"):
        sql_script._assert_read_only("DELETE FROM accounts")
    with pytest.raises(SystemExit, match="only SELECT"):
        sql_script._assert_read_only("INSERT INTO accounts DEFAULT VALUES")
    with pytest.raises(SystemExit, match="one statement"):
        sql_script._assert_read_only("SELECT 1; SELECT 2")


def test_sql_wrong_code_fails(api, monkeypatch):
    from ledger.db.engine import get_owner_engine
    from sqlalchemy import text
    from scripts import sql as sql_script

    with get_owner_engine().begin() as connection:
        connection.execute(text("UPDATE totp_factor SET last_accepted_step = NULL"))

    totp = pyotp.TOTP(TEST_TOTP_SECRET)
    current = int(__import__("time").time()) // 30
    blocked = {totp.generate_otp(current + offset) for offset in (-1, 0, 1)}
    code = next(c for c in ("000000", "111111", "222222") if c not in blocked)
    monkeypatch.setenv("CODE", code)
    monkeypatch.setattr(sql_script.sys, "argv", ["sql.py", "SELECT 1 AS n"])
    assert sql_script.main() == 1
