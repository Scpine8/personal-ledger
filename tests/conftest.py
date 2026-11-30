import os
from collections.abc import Generator
from pathlib import Path
from urllib.parse import urlparse

import pytest
from fastapi.testclient import TestClient

from ledger.config import get_settings
from ledger.db.engine import reset_engine
from ledger.providers.factory import reset_provider

_LEDGER_TABLES = (
    "investment_transactions",
    "holdings",
    "transactions",
    "balance_snapshots",
    "accounts",
    "securities",
    "items",
    "account_exclusions",
)


def _database_url_from_file(path: Path) -> str:
    if not path.is_file():
        return ""
    for line in path.read_text().splitlines():
        stripped = line.strip()
        if stripped.startswith("DATABASE_URL="):
            return stripped.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def _live_database_hosts() -> set[str]:
    hosts = set()
    for raw in (
        os.environ.get("DATABASE_URL", ""),
        _database_url_from_file(Path(".env")),
        _database_url_from_file(Path(".env.local")),
    ):
        host = _host(raw)
        if host:
            hosts.add(host)
    return hosts


def _reject_unsafe_test_database(test_url: str, live_hosts: set[str]) -> str:
    cleaned = test_url.strip()
    host = _host(cleaned)
    if not cleaned or not host or host in live_hosts:
        pytest.fail("TEST_DATABASE_URL is required and must not be the live Neon database")
    return cleaned


@pytest.fixture
def api(monkeypatch) -> Generator[TestClient, None, None]:
    test_url = _reject_unsafe_test_database(
        os.environ.get("TEST_DATABASE_URL", ""),
        _live_database_hosts(),
    )

    monkeypatch.setenv("DATABASE_URL", test_url)
    monkeypatch.setenv("API_KEY", "test-key")
    monkeypatch.setenv("PLAID_CLIENT_ID", "")
    monkeypatch.setenv("PLAID_SECRET", "")
    monkeypatch.setenv("WEBHOOK_SECRET", "hook-secret")
    get_settings.cache_clear()
    reset_engine()
    reset_provider()

    from ledger.api.app import create_app

    with TestClient(create_app()) as client:
        yield client

    from sqlalchemy import text

    from ledger.db.engine import get_engine

    with get_engine().begin() as connection:
        connection.execute(
            text("TRUNCATE TABLE " + ", ".join(_LEDGER_TABLES) + " RESTART IDENTITY CASCADE")
        )
    get_settings.cache_clear()
    reset_engine()
    reset_provider()


@pytest.fixture
def auth() -> dict[str, str]:
    return {"X-API-Key": "test-key"}
