def test_vercel_entrypoint_exports_the_ledger_app():
    import app as entry
    from ledger.api.app import app as application

    assert entry.app is application


def test_home_page_is_the_connect_ui(api):
    response = api.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    body = response.text
    assert "Connect institution" in body
    assert "Sync all" in body
    assert "Actions" in body
    assert ".loader" in body
    assert "confirm-modal" in body
    assert 'id="sync-modal"' in body
    assert 'id="sync-progress"' in body
    assert 'id="sync-close"' in body
    assert "sync-check" in body
    assert "sync-fail" in body
    assert "Promise.all" in body
    assert "openSyncModal" in body
    assert "error_code" in body
    assert "error_message" in body
    assert "showSyncError" in body
    assert "Last synced" in body
    assert "Institution" in body
    assert 'sortKey === "institution"' in body
    assert "user_good" not in body
    assert "First Platypus Bank" not in body
    assert "Reconnect" in body
    assert "Recent transactions" not in body
    assert "/v1/transactions" not in body
    assert "test-key" not in body
    assert "Authenticator code" in body
    assert 'id="workspace" hidden' in body
    assert 'id="session-form"' in body
    assert "/v1/session" in body
    assert "ledger.sessionExpires" in body
    assert "/v1/link/token" in body
    assert "/v1/accounts" in body
    assert "/v1/items/" in body
    assert "Save the API key" not in body
    assert "dev-local-key" not in body
    assert "checkSession" in body
    assert "sessionLive" in body
    assert "armSessionCheck" in body
    assert "onSessionTimer" in body
    assert "setInterval(checkSession" not in body
