import pytest

from ledger.config import Settings, get_settings
from ledger.db.engine import _normalize_database_url, _require_postgres, get_engine, reset_engine


def test_postgres_url_names_the_psycopg_driver():
    neon = "postgresql://user:secret@ep-example-pooler.neon.tech/neondb?sslmode=require"
    normalized = _normalize_database_url(neon)
    assert normalized == (
        "postgresql+psycopg://user:secret@ep-example-pooler.neon.tech/neondb?sslmode=require"
    )
    assert _require_postgres(neon) == normalized


def test_legacy_postgres_scheme_and_existing_driver_are_accepted():
    legacy = "postgres://user:secret@db.example/neondb"
    assert _require_postgres(legacy) == "postgresql+psycopg://user:secret@db.example/neondb"
    already = "postgresql+psycopg://user:secret@db.example/neondb?sslmode=require"
    assert _require_postgres(already) == already


def test_url_scheme_is_matched_case_insensitively_and_whitespace_is_stripped():
    mixed = "  PostgreSQL://user:secret@db.example/neondb  "
    assert _require_postgres(mixed) == "postgresql+psycopg://user:secret@db.example/neondb"


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "sqlite:///./data/ledger.sqlite",
        "sqlite:///:memory:",
        "mysql://user:secret@db.example/ledger",
        "postgresql+asyncpg://user:secret@db.example/ledger",
        "postgresql+psycopg2://user:secret@db.example/ledger",
    ],
)
def test_non_postgres_url_is_rejected(url):
    with pytest.raises(RuntimeError, match="Postgres"):
        _require_postgres(url)


def test_get_engine_rejects_sqlite_before_opening_a_connection(monkeypatch):
    monkeypatch.setenv("LEDGER_OWNER_DATABASE_URL", "sqlite:///./data/ledger.sqlite")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    get_settings.cache_clear()
    reset_engine()
    try:
        with pytest.raises(RuntimeError, match="Postgres"):
            get_engine()
    finally:
        reset_engine()
        get_settings.cache_clear()


def test_health_reports_postgres_without_opening_a_connection():
    from ledger.api.routes.health import health

    body = health(Settings(owner_database_url="postgresql://user:secret@db.example/neondb"))
    assert body.status == "ok"
    assert body.database == "postgres"
    assert "secret" not in body.model_dump_json()


def test_health_rejects_a_non_postgres_url():
    with pytest.raises(RuntimeError, match="Postgres"):
        _require_postgres("sqlite:///./data/ledger.sqlite")
