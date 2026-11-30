import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError, ProgrammingError

from ledger.config import get_settings
from ledger.db.engine import dispose_reader_engine, get_reader_engine, session_scope
from ledger.services.auth import issue_session
from ledger.services.db_lock import (
    ReaderRoleError,
    _role_name,
    _sql_literal,
    activate_reader_from_sessions,
    disable_reader_role,
    init_reader_role,
    reader_database_url,
)


def test_init_reader_role_is_idempotent(api):
    assert init_reader_role() == "ledger_reader"
    assert init_reader_role() == "ledger_reader"


def test_invalid_reader_role_name_is_rejected(api, monkeypatch):
    monkeypatch.setenv("LEDGER_READER_ROLE", "bad;role")
    get_settings.cache_clear()
    try:
        with pytest.raises(ReaderRoleError, match="Invalid reader role"):
            _role_name()
    finally:
        monkeypatch.delenv("LEDGER_READER_ROLE", raising=False)
        get_settings.cache_clear()


def test_sql_literal_escapes_quotes():
    assert _sql_literal("a'b") == "'a''b'"


def test_nologin_rejects_reader_connections(api):
    disable_reader_role()
    engine = create_engine(reader_database_url("any-password"), pool_pre_ping=True)
    with pytest.raises((OperationalError, ProgrammingError)):
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    engine.dispose()


def test_expiry_disposes_the_reader_pool(api):
    from datetime import timedelta

    with session_scope() as db:
        token, _expires = issue_session(db, ttl=timedelta(seconds=-1))
    assert api.get("/v1/accounts", headers={"X-API-Key": token}).status_code == 401
    with pytest.raises(RuntimeError, match="locked"):
        get_reader_engine()


def test_activate_with_no_sessions_locks(api):
    dispose_reader_engine()
    with session_scope() as db:
        assert activate_reader_from_sessions(db) is False
    with pytest.raises(RuntimeError, match="locked"):
        get_reader_engine()
