import pytest

from ledger.db.engine import _normalize_database_url, _require_postgres


def test_postgres_url_names_the_psycopg_driver():
    neon = "postgresql://user:secret@ep-example-pooler.neon.tech/neondb?sslmode=require"
    normalized = _normalize_database_url(neon)
    assert normalized.startswith("postgresql+psycopg://")
    assert "secret" in normalized
    assert _require_postgres(neon).startswith("postgresql+psycopg://")


def test_non_postgres_url_is_rejected():
    with pytest.raises(RuntimeError, match="Postgres"):
        _require_postgres("sqlite:///./data/ledger.sqlite")
    with pytest.raises(RuntimeError, match="Postgres"):
        _require_postgres("")
