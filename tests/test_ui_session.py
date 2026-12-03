import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "src" / "ledger" / "ui" / "index.html"
NODE = shutil.which("node")


def _page() -> str:
    return PAGE.read_text(encoding="utf-8")


def _clock() -> str:
    page = _page()
    start = page.index("    function sessionExpiry")
    end = page.index("    function loggedOut")
    return page[start:end]


@pytest.mark.skipif(NODE is None, reason="node is required to run the session clock")
def test_session_clock_edges():
    script = _clock() + """
const assert = (condition, message) => {
  if (!condition) {
    console.error(message);
    process.exit(1);
  }
};
const now = Date.parse("2026-12-03T22:00:00.000Z");
const later = new Date(now + 15 * 60 * 1000).toISOString();

assert(sessionExpiry("") === null, "blank expiry");
assert(sessionExpiry("not-a-date") === null, "unparseable expiry");
assert(sessionExpiry(later) === Date.parse(later), "iso expiry");

assert(sessionIsLive("", later, now) === false, "missing key");
assert(sessionIsLive("token", "", now) === false, "missing expiry");
assert(sessionIsLive("token", "yesterday", now) === false, "bad expiry");
assert(sessionIsLive("token", later, Date.parse(later)) === false, "exact expiry is over");
assert(sessionIsLive("token", later, Date.parse(later) - 1) === true, "one millisecond remains");
assert(sessionIsLive("token", later, now) === true, "fresh session");

assert(sessionCheckDelay("", now) === null, "delay without expiry");
assert(sessionCheckDelay(later, Date.parse(later)) === null, "delay at expiry");
assert(sessionCheckDelay(later, Date.parse(later) + 5) === null, "delay after expiry");
assert(sessionCheckDelay(later, Date.parse(later) - 0.4) === 1, "sub-millisecond delay waits a millisecond");
assert(sessionCheckDelay(later, now) === Date.parse(later) - now, "delay matches the remaining time");

assert(sessionCheckPlan(false, true, false) === "ignore", "signed-out screen stays put");
assert(sessionCheckPlan(true, false, true) === "keep", "focus does not reset a pending timer");
assert(sessionCheckPlan(true, false, false) === "arm", "an early timer rearms once");
assert(sessionCheckPlan(false, false, false) === "end", "open accounts close when the session is over");
assert(sessionCheckPlan(false, false, true) === "end", "a stale timer still closes the accounts");
"""
    completed = subprocess.run(
        [NODE, "-"],
        input=script,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout


def test_session_timer_rechecks_after_dropping_its_id():
    callback = _page().split("function onSessionTimer()", 1)[1].split("function setStatus", 1)[0]
    assert callback.index("sessionCheckTimer = null") < callback.index("checkSession()")


def test_expired_session_does_not_keep_polling_plaid():
    page = _page()
    refresh = page.split("async function refresh()", 1)[1].split("function openSyncModal", 1)[0]
    assert 'api("/v1/items/health"' in refresh
    assert "if (!sessionLive()) throw err" in refresh
    assert refresh.index("if (!sessionLive()) return") < refresh.index('api("/v1/accounts")')
    check = page.split("function checkSession()", 1)[1].split("function onSessionTimer", 1)[0]
    assert "fetch(" not in check
    assert "/v1/" not in check
