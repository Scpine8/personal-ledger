import pytest

from tests.conftest import _database_url_from_file, _host, _reject_unsafe_test_database

LIVE = "ep-live.pooler.neon.tech"


def test_host_ignores_userinfo_database_name_and_query():
    url = "postgresql://owner:secret@Ep-Live.pooler.neon.tech/neondb?sslmode=require"
    assert _host(url) == LIVE


def test_throwaway_database_on_another_host_is_allowed():
    allowed = _reject_unsafe_test_database(
        "postgresql://owner:secret@localhost/ledger_test",
        {LIVE},
    )
    assert allowed.startswith("postgresql://")


def test_whitespace_around_a_safe_url_is_stripped():
    allowed = _reject_unsafe_test_database(
        "  postgresql://owner:secret@localhost/ledger_test  ",
        {LIVE},
    )
    assert allowed == "postgresql://owner:secret@localhost/ledger_test"


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "postgresql:///ledger_test",
        f"postgresql://owner:secret@{LIVE}/other_db",
        f"postgresql://owner:secret@{LIVE.upper()}/neondb?sslmode=require",
    ],
)
def test_missing_or_live_database_is_refused_before_connect(url):
    with pytest.raises(pytest.fail.Exception, match="live Neon"):
        _reject_unsafe_test_database(url, {LIVE})


def test_env_file_parser_reads_a_quoted_database_url(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "# DATABASE_URL=ignored",
                "API_KEY=dev",
                'DATABASE_URL="postgresql://owner:secret@db.example/neondb"',
                "DATABASE_URL=postgresql://second@db.example/ignored",
            ]
        )
    )
    assert _database_url_from_file(env_file) == "postgresql://owner:secret@db.example/neondb"


def test_env_file_parser_reads_single_quotes_and_a_missing_file(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("DATABASE_URL='postgresql://owner:secret@db.example/neondb'\n")
    assert _database_url_from_file(env_file) == "postgresql://owner:secret@db.example/neondb"
    assert _database_url_from_file(tmp_path / "missing.env") == ""
